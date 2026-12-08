"""Parity: the Rust smart auto-select decision vs the Python reference.

The migration moves the algorithm to ``zen-core::smart_select``; the Python copy
stays only as a fallback until the cutover stage. This test feeds the same
matrix to both and compares the full selection, including the persisted
``routing_rules`` shape and JSON round-tripping of non-finite latencies.

Run:

    .venv/bin/python -m unittest tests.test_smart_select_parity -v
"""

from __future__ import annotations

import json
import math
import os
import random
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
from zapret_zen.services.smart_autoselect import (  # noqa: E402
    StrategyScan,
    _python_normalize_domain,
    _python_select_smart,
    normalize_domain,
    select_smart,
)

DOMAINS = ["a.example", "b.example", "c.example", "d.example"]


def _scan(
    strategy_id: str,
    order: int,
    covered: list[str],
    latencies: dict[str, float] | None = None,
    status: str = "ok",
) -> StrategyScan:
    return StrategyScan(
        strategy_id=strategy_id,
        order=order,
        covered=frozenset(covered),
        latencies=latencies or {},
        status=status,
        error="",
    )


def _payload(scans: list[StrategyScan], domains: list[str], cancelled: bool) -> dict:
    rows = []
    for index, scan in enumerate(scans):
        try:
            order = int(scan.order)
        except (TypeError, ValueError):
            order = index
        latencies = {
            str(key): value
            for key, value in dict(scan.latencies or {}).items()
            if not (isinstance(value, float) and not math.isfinite(value))
        }
        rows.append(
            {
                "strategy_id": str(scan.strategy_id),
                "order": order,
                "covered": list(scan.covered),
                "latencies": latencies,
                "status": str(scan.status),
                "error": str(scan.error or ""),
            }
        )
    return json.loads(
        zapret_zen_core.smart_select_json(
            json.dumps(rows, ensure_ascii=False),
            json.dumps(domains, ensure_ascii=False),
            bool(cancelled),
        )
    )


def _reference(scans: list[StrategyScan], domains: list[str], cancelled: bool) -> dict:
    selection = _python_select_smart(scans, all_domains=domains, cancelled=cancelled)
    return {
        "status": selection.status,
        "cancelled": selection.cancelled,
        "base_strategy_id": selection.base_strategy_id,
        "base_covered": list(selection.base_covered),
        "rules": [
            {
                "strategy_id": rule.strategy_id,
                "domains": list(rule.domains),
                "average_latency": rule.average_latency,
            }
            for rule in selection.rules
        ],
        "uncovered": list(selection.uncovered),
        "scanned": list(selection.scanned),
        "average_latency": selection.average_latency,
        "covered_count": selection.covered_count,
        "all_domains_count": selection.all_domains_count,
        "routing_rules": selection.to_routing_rules(),
    }


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class SmartSelectParityTests(unittest.TestCase):
    def assert_parity(
        self,
        scans: list[StrategyScan],
        domains: list[str],
        *,
        cancelled: bool = False,
    ) -> None:
        expected = _reference(scans, domains, cancelled)
        actual = _payload(scans, domains, cancelled)
        self.assertEqual(actual["status"], expected["status"])
        self.assertEqual(actual["cancelled"], expected["cancelled"])
        self.assertEqual(actual["base_strategy_id"], expected["base_strategy_id"])
        self.assertEqual(actual["base_covered"], expected["base_covered"])
        self.assertEqual(actual["uncovered"], expected["uncovered"])
        self.assertEqual(actual["scanned"], expected["scanned"])
        self.assertEqual(actual["covered_count"], expected["covered_count"])
        self.assertEqual(actual["all_domains_count"], expected["all_domains_count"])
        self.assertEqual(actual["routing_rules"], expected["routing_rules"])
        self.assertEqual(len(actual["rules"]), len(expected["rules"]))
        for left, right in zip(actual["rules"], expected["rules"]):
            self.assertEqual(left["strategy_id"], right["strategy_id"])
            self.assertEqual(left["domains"], right["domains"])
            if right["average_latency"] is None:
                self.assertIsNone(left["average_latency"])
            else:
                self.assertAlmostEqual(left["average_latency"], right["average_latency"])
        if expected["average_latency"] is None:
            self.assertIsNone(actual["average_latency"])
        else:
            self.assertAlmostEqual(actual["average_latency"], expected["average_latency"])

    def test_domain_normalization_matches_python(self) -> None:
        values = [
            "https://Example.COM/watch?v=1",
            "example.com:8443",
            "http://cdn.example.org:443/path",
            "example.com.",
            "  Googlevideo.COM ",
            "192.168.1.1",
            "10.0.0.1:443",
            "2001:db8::1",
            "[2001:db8::1]",
            "[2001:db8::1]:443",
            "http://[2001:db8::1]/",
            "",
            "   ",
            "localhost",
            "bad domain",
            "-leading.example",
            "double..dots",
            "example.c0m-",
            "_dmarc.example.com",
            "xn--80ak6aa92e.com",
            "XN--P1AI.XN--P1ACF",
            "мир.рф",
            "яндекс.рф",
            "пример.испытание",
            "EXAMPLE.ORG.",
        ]
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(
                    zapret_zen_core.smart_normalize_domain(value),
                    _python_normalize_domain(value),
                )

    def test_fixed_matrix(self) -> None:
        self.assert_parity(
            [
                _scan("small", 0, ["a.example"]),
                _scan("big", 1, ["a.example", "b.example", "c.example"]),
            ],
            DOMAINS,
        )
        self.assert_parity(
            [
                _scan("base", 0, ["a.example", "b.example"]),
                _scan("partial", 1, ["a.example", "c.example"]),
                _scan("wide", 2, ["c.example", "d.example"]),
            ],
            DOMAINS,
        )
        self.assert_parity(
            [
                _scan("slow", 0, ["a.example", "b.example"], {"a.example": 300.0}),
                _scan("fast", 1, ["a.example", "b.example"], {"a.example": 100.0}),
            ],
            DOMAINS,
        )
        self.assert_parity(
            [
                _scan(
                    "noisy",
                    0,
                    ["a.example", "b.example"],
                    {"a.example": float("nan"), "b.example": -5.0},
                ),
                _scan("clean", 1, ["a.example", "b.example"], {"a.example": 20.0}),
            ],
            DOMAINS,
        )
        self.assert_parity(
            [
                _scan("broken", 0, ["a.example", "b.example"], status="error"),
                _scan("alive", 1, ["a.example"]),
            ],
            DOMAINS,
        )
        self.assert_parity([], DOMAINS, cancelled=True)
        self.assert_parity(
            [
                _scan("same", 0, ["a.example"]),
                _scan("same", 1, ["a.example", "b.example", "c.example"]),
            ],
            DOMAINS,
        )

    def test_random_matrices(self) -> None:
        source = random.Random(20261208)
        statuses = ["ok", "ok", "ok", "error", "cancelled"]
        for case in range(120):
            strategies = source.randint(0, 6)
            scans = []
            for index in range(strategies):
                covered = [
                    domain
                    for domain in DOMAINS
                    if source.random() > 0.45
                ]
                latencies = {
                    domain: round(source.uniform(0.0, 500.0), 1)
                    for domain in covered
                    if source.random() > 0.5
                }
                scans.append(
                    _scan(
                        f"s{case}-{index}",
                        source.randint(0, 9),
                        covered,
                        latencies,
                        status=source.choice(statuses),
                    )
                )
            domains = list(DOMAINS)
            source.shuffle(domains)
            if source.random() > 0.7:
                domains = domains + ["x.example", "https://A.example/"]
            with self.subTest(case=case):
                self.assert_parity(
                    scans,
                    domains,
                    cancelled=source.random() > 0.8,
                )

    def test_public_delegation_returns_the_same_objects(self) -> None:
        scans = [
            _scan("base", 0, ["a.example", "b.example"]),
            _scan("rest", 1, ["c.example", "d.example"]),
        ]
        with mock.patch.dict(os.environ, {core_bridge.ENV_FLAG: core_bridge.RUST_VALUE}):
            self.assertTrue(core_bridge.enabled())
            delegated = select_smart(scans, all_domains=DOMAINS)
            normalized = normalize_domain("https://A.Example/x")
        reference = _python_select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(delegated, reference)
        self.assertEqual(normalized, "a.example")


if __name__ == "__main__":
    unittest.main(verbosity=2)
