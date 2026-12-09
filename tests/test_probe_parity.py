"""Parity for probe parsing and probe delegation.

The Rust probe runner is covered by `cargo test` with a fake command runner;
these checks only exercise the pure parser and the no-network failure paths, so
they stay offline and deterministic.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

try:
    import zapret_zen_core  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - depends on the local build
    zapret_zen_core = None

from zapret_zen.services import core_bridge  # noqa: E402
from zapret_zen.services.components import _parse_ping_latency  # noqa: E402


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class ProbeParityTests(unittest.TestCase):
    def test_ping_latency_matches_python(self) -> None:
        cases = [
            "time=12ms",
            "time=0.045 ms",
            "время=15мс",
            "time<1ms",
            "tiempo=0,5 ms",
            "temps=3 milliseconds",
            "time=9 миллисекунд",
            "Destination host unreachable",
            "",
            "time=1.234ms",
            "time=99.995ms",
        ]
        for text in cases:
            with self.subTest(text=text):
                reference = self._python_parse(text)
                self.assertEqual(zapret_zen_core.parse_ping_latency(text), reference)

    def _python_parse(self, text: str) -> float | None:
        with mock.patch.object(core_bridge, "enabled", return_value=False):
            return _parse_ping_latency(text)

    def test_empty_target_fails_without_running_commands(self) -> None:
        payload = json.loads(
            zapret_zen_core.probe_target_json('{"type":"url","url":""}')
        )
        self.assertEqual(payload, {"status": "failed", "latency_ms": None})
        payload = json.loads(
            zapret_zen_core.probe_target_json('{"type":"ping","host":""}')
        )
        self.assertEqual(payload, {"status": "failed", "latency_ms": None})

    def test_delegation_uses_the_native_parser(self) -> None:
        with mock.patch.dict(os.environ, {core_bridge.ENV_FLAG: core_bridge.RUST_VALUE}):
            self.assertTrue(core_bridge.enabled())
            self.assertEqual(_parse_ping_latency("time=12ms"), 12.0)
            self.assertEqual(_parse_ping_latency("time<1ms"), 0.5)
            self.assertIsNone(_parse_ping_latency("no time here"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
