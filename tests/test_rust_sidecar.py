"""Tests for the ``zapret-zen-core`` sidecar transport.

``RustSidecarTransport`` is Qt-free, so it can be exercised with a fake sidecar
process: a small Python script launched with ``sys.executable`` that speaks the
same newline-JSON protocol. No compiled Rust binary and no display are required;
the tests are fully offline.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from zapret_zen.services.rust_sidecar import (  # noqa: E402
    RustSidecarTransport,
    find_binary,
    is_portable_install,
)


_FAKE_SIDECAR = r'''\
import json, sys

for line in sys.stdin:
    msg = line.strip()
    if not msg:
        continue
    req = json.loads(msg)
    rid = req.get("id", "")
    action = req.get("action", "")
    payload = req.get("payload", {})
    if action == "shutdown":
        sys.stdout.write(json.dumps({
            "id": rid, "action": action, "ok": True, "payload": {}
        }) + "\n")
        sys.stdout.flush()
        break
    if action == "list_actions":
        sys.stdout.write(json.dumps({
            "id": rid, "action": action, "ok": True,
            "payload": {"actions": ["ping", "progress", "list_actions"]}
        }) + "\n")
        sys.stdout.flush()
        continue
    if action == "progress":
        sys.stdout.write(json.dumps({
            "id": rid, "action": action, "ok": True,
            "kind": "progress", "payload": {"step": "go"}
        }) + "\n")
        sys.stdout.flush()
        sys.stdout.write(json.dumps({
            "id": rid, "action": action, "ok": True,
            "payload": {"saw_action": action, "n": len(payload)}
        }) + "\n")
        sys.stdout.flush()
        continue
    if action == "fail":
        sys.stdout.write(json.dumps({
            "id": rid, "action": action, "ok": False,
            "error": "boom", "source": "backend"
        }) + "\n")
        sys.stdout.flush()
        continue
    if action == "crash":
        # Close stdout without replying: simulates a dying sidecar.
        sys.stdout.close()
        break
    if action == "crash_stderr":
        sys.stderr.write("failed to initialise the core: permission denied\n")
        sys.stderr.flush()
        sys.stdout.close()
        break
    sys.stdout.write(json.dumps({
        "id": rid, "action": action, "ok": True,
        "payload": {"echo": payload}
    }) + "\n")
    sys.stdout.flush()
'''


def _fake_script(path: Path) -> None:
    path.write_text(textwrap.dedent(_FAKE_SIDECAR), encoding="utf-8")


def _make_transport(script: Path, **kwargs) -> RustSidecarTransport:
    """Spawn the fake script as the sidecar and return a transport over it."""
    return RustSidecarTransport.try_create(
        install_root=script.parent,
        binary=script,
        **kwargs,
    )


class UntransportableBinaryTests(unittest.TestCase):
    """The factory must not blow up when the binary is missing/rejected."""

    def test_factory_returns_none_when_binary_is_missing(self) -> None:
        missing = Path(tempfile.gettempdir()) / "definitely-not-zapret-zen-core.exe"
        transport = _make_transport(missing)
        self.assertIsNone(transport)


class FakeSidecarTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.script = Path(self._tmp.name) / "fake_sidecar.py"
        _fake_script(self.script)
        self.transport = _make_transport(self.script)

    def tearDown(self) -> None:
        try:
            if self.transport is not None:
                self.transport.shutdown()
        except Exception:
            pass
        self._tmp.cleanup()

    def _drain(self) -> list[dict]:
        replies: list[dict] = []
        for _ in range(50):
            replies.extend(self.transport.poll())
            if replies:
                break
        return replies

    def test_supported_actions_handshake(self) -> None:
        actions = self.transport.supported_actions(timeout=2.0)
        self.assertIn("ping", actions)
        self.assertIn("list_actions", actions)

    def _wait_reply(self, task_id: str) -> dict | None:
        for _ in range(200):
            for reply in self.transport.poll():
                if reply.get("id") == task_id and reply.get("kind") != "progress":
                    return reply
            import time

            time.sleep(0.01)
        self.fail(f"no reply for {task_id}")

    def test_request_reply_round_trip(self) -> None:
        transport = self.transport
        self.assertTrue(transport)
        self.assertTrue(transport.available)
        payload = {"key": "value"}
        task_id = transport.submit("echo", payload)
        reply = self._wait_reply(task_id)
        self.assertTrue(reply["ok"])
        self.assertIsNone(reply.get("kind"))
        self.assertEqual(reply["payload"]["echo"], payload)

    def test_progress_is_routed_to_callback_not_poll(self) -> None:
        seen: list[dict] = []
        transport = _make_transport(self.script, on_progress=seen.append)
        try:
            task_id = transport.submit("progress", {"x": 1})
            reply = None
            for _ in range(200):
                for item in transport.poll():
                    if item.get("id") == task_id and item.get("kind") != "progress":
                        reply = item
                        break
                if reply is not None:
                    break
                import time

                time.sleep(0.01)
            self.assertIsNotNone(reply)
            self.assertTrue(reply["ok"])
            self.assertEqual(reply["payload"]["saw_action"], "progress")
            # Progress must have reached the callback, not the poll queue.
            self.assertTrue(any(p.get("kind") == "progress" for p in seen))
            for p in transport.poll():
                self.assertNotEqual(p.get("kind"), "progress")
        finally:
            transport.shutdown()

    def test_failure_reply_is_surfaced(self) -> None:
        task_id = self.transport.submit("fail", {})
        reply = self._wait_reply(task_id)
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"], "boom")
        self.assertEqual(reply["source"], "backend")

    def test_shutdown_stops_the_process(self) -> None:
        transport = self.transport
        pid = transport.pid
        self.assertIsNotNone(pid)
        transport.shutdown()
        self.assertFalse(transport.available)
        self.assertTrue(transport.at_eof())

    def test_mid_flight_death_fails_pending_requests(self) -> None:
        transport = self.transport
        task_id = transport.submit("crash", {})
        # The reader sees EOF and must surface a failure for the pending request.
        for _ in range(200):
            replies = transport.poll()
            if any(r.get("id") == task_id for r in replies):
                break
            import time

            time.sleep(0.01)
        else:
            self.fail("pending request never failed after EOF")
        self.assertFalse(transport.available)
        failures = [r for r in replies if r.get("id") == task_id]
        self.assertTrue(failures)
        self.assertFalse(failures[-1]["ok"])
        self.assertIn("exited", failures[-1].get("error", ""))
        self.assertEqual(failures[-1]["source"], "backend")


class LocateBinaryTests(unittest.TestCase):
    def test_binary_search_prefers_explicit_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "zapret-zen-core"
            with open(fake, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\n")
            original = os.environ.get("ZAPRET_ZEN_CORE_SIDECAR")
            try:
                os.environ["ZAPRET_ZEN_CORE_SIDECAR"] = str(fake)
                found = find_binary(Path(tmp))
            finally:
                if original is None:
                    os.environ.pop("ZAPRET_ZEN_CORE_SIDECAR", None)
                else:
                    os.environ["ZAPRET_ZEN_CORE_SIDECAR"] = original
            self.assertEqual(Path(found), fake)

    def test_binary_search_finds_the_packaged_sidecar_next_to_the_exe(self) -> None:
        name = "zapret-zen-core.exe" if sys.platform.startswith("win") else "zapret-zen-core"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = root / name
            fake.write_text("x", encoding="utf-8")
            original = os.environ.pop("ZAPRET_ZEN_CORE_SIDECAR", None)
            try:
                self.assertEqual(find_binary(root), fake)
            finally:
                if original is not None:
                    os.environ["ZAPRET_ZEN_CORE_SIDECAR"] = original

    def test_source_checkout_uses_the_repo_data_root(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src" / "zapret_zen").mkdir(parents=True)
            with mock.patch(
                "zapret_zen.runtime_env.is_packaged_runtime", return_value=False
            ):
                self.assertTrue(is_portable_install(root))
            with mock.patch(
                "zapret_zen.runtime_env.is_packaged_runtime", return_value=True
            ):
                self.assertFalse(is_portable_install(root))

    def test_portable_flag_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            portable = root / "portable.flag"
            self.assertFalse(is_portable_install(root))
            portable.write_text("1", encoding="utf-8")
            self.assertTrue(is_portable_install(root))


class SidecarWindowFlagTests(unittest.TestCase):
    def test_no_window_flags_are_empty_off_windows(self) -> None:
        from zapret_zen.services import rust_sidecar

        with mock.patch.object(rust_sidecar.os, "name", "posix"):
            self.assertEqual(rust_sidecar._no_window_flags(), {})

    def test_no_window_flags_hide_the_console_on_windows(self) -> None:
        from zapret_zen.services import rust_sidecar

        with mock.patch.object(rust_sidecar.os, "name", "nt"):
            flags = rust_sidecar._no_window_flags()
        self.assertIn("creationflags", flags)
        self.assertEqual(flags["creationflags"], 0x0800_0000)


class SidecarExitCodeTests(unittest.TestCase):
    def test_eof_reports_the_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_sidecar.py"
            _fake_script(script)
            transport = _make_transport(script)
            try:
                task_id = transport.submit("crash", {})
                reply = None
                for _ in range(300):
                    for item in transport.poll():
                        if item.get("id") == task_id:
                            reply = item
                    if reply is not None:
                        break
                    time.sleep(0.01)
                self.assertIsNotNone(reply)
                self.assertFalse(reply.get("ok"))
                self.assertIn("exit code", str(reply.get("error", "")))
            finally:
                transport.shutdown()


class SidecarStderrTests(unittest.TestCase):
    def test_exit_error_includes_the_stderr_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "fake_sidecar.py"
            _fake_script(script)
            transport = _make_transport(script)
            try:
                task_id = transport.submit("crash_stderr", {})
                reply = None
                for _ in range(300):
                    for item in transport.poll():
                        if item.get("id") == task_id:
                            reply = item
                    if reply is not None:
                        break
                    time.sleep(0.01)
                self.assertIsNotNone(reply)
                self.assertFalse(reply.get("ok"))
                self.assertIn("permission denied", str(reply.get("error", "")))
            finally:
                transport.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)