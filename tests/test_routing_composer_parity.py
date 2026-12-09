"""Parity: Rust routing composer vs the Python reference.

`tests/test_strategy_composer.py` already runs the same suite through both
implementations when the native module is built. This module adds randomized
matrices and the dataclass-to-mapping path so edge cases are compared too.
"""

from __future__ import annotations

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

from zapret_zen.domain.routing import RoutingRule  # noqa: E402
from zapret_zen.services import core_bridge  # noqa: E402
from zapret_zen.services.strategy_composer import (  # noqa: E402
    compose_with_report,
)

FILTERS = [
    "--filter-tcp=443",
    "--filter-tcp=80,443",
    "--filter-udp=443",
    "--filter-udp=19294-19344",
    "--filter-l7=stun",
]


def _python_compose(base, rules, strategies):
    with mock.patch.object(core_bridge, "enabled", return_value=False):
        return compose_with_report(base, rules, strategies)


def _rust_compose(base, rules, strategies):
    with mock.patch.dict(os.environ, {core_bridge.ENV_FLAG: core_bridge.RUST_VALUE}):
        return compose_with_report(base, rules, strategies)


def _base(rng: random.Random) -> list[str]:
    argv = [f"--wf-tcp-out={rng.choice(['80', '443', '80,443', '1024-65535'])}"]
    if rng.random() > 0.5:
        argv.append("--qnum=200")
    argv.extend(rng.sample(FILTERS, k=rng.randint(1, 2)))
    argv.append(f"--name=base-{rng.randint(1, 3)}")
    for index in range(rng.randint(0, 2)):
        argv.append("--new")
        argv.extend(rng.sample(FILTERS, k=1))
        argv.append(f"--name=base-extra-{index}")
    return argv


def _strategy(rng: random.Random) -> list[str]:
    argv = [f"--wf-tcp-out={rng.choice(['443', '8443', '443,8443'])}"]
    if rng.random() > 0.6:
        argv.extend(["--template=t", "--lua-desync=split:pos=1", "--new"])
    for index in range(rng.randint(1, 3)):
        if index:
            argv.append("--new")
        if rng.random() > 0.5:
            argv.append("--import=t")
        argv.extend(rng.sample(FILTERS, k=1))
        if rng.random() > 0.5:
            argv.append(f"--hostlist=list-{rng.randint(1, 3)}.txt")
        if rng.random() > 0.5:
            argv.append(f"--ipset=ipset-{rng.randint(1, 3)}.txt")
        if rng.random() > 0.7:
            argv.append("--qnum=201")
        argv.append(f"--name=strategy-{rng.randint(1, 4)}")
    return argv


def _rules(rng: random.Random, strategy_ids: list[str]) -> list[dict]:
    rules = []
    for index in range(rng.randint(0, 4)):
        hostlist = [
            rng.choice(
                [
                    "a.example",
                    "b.example",
                    "c.example",
                    "googlevideo.com",
                    "bad domain",
                    ".D.example",
                ]
            )
            for _ in range(rng.randint(0, 3))
        ]
        rule = {
            "id": rng.choice(["", f"r{index}", "same"]),
            "enabled": rng.random() > 0.15,
            "hostlist": hostlist,
            "strategy_id": rng.choice(strategy_ids + ["missing|strategy"]),
            "sections": rng.choice([[], ["tcp:443"], ["udp:443"], ["l7:stun"], ["nope"]]),
        }
        rules.append(rule)
    return rules


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class RoutingComposerParityTests(unittest.TestCase):
    def assert_parity(self, base, rules, strategies) -> None:
        expected = _python_compose(base, rules, strategies)
        actual = _rust_compose(base, rules, strategies)
        self.assertEqual(actual.argv, expected.argv)
        self.assertEqual(actual.applied, expected.applied)
        self.assertEqual(
            [(issue.rule_id, issue.code, issue.level, issue.index) for issue in actual.skipped],
            [(issue.rule_id, issue.code, issue.level, issue.index) for issue in expected.skipped],
        )
        self.assertEqual(
            [(issue.rule_id, issue.code, issue.level, issue.index) for issue in actual.warnings],
            [(issue.rule_id, issue.code, issue.level, issue.index) for issue in expected.warnings],
        )

    def test_dataclass_rules_are_serialized(self) -> None:
        rule = RoutingRule(
            id="dt",
            hostlist=("a.example",),
            strategy_id="s",
            sections=(),
            enabled=True,
        )
        self.assert_parity(
            ["--filter-tcp=443", "--name=base"],
            [rule],
            {"s": ["--filter-tcp=443", "--name=route"]},
        )

    def test_random_matrices(self) -> None:
        rng = random.Random(20261208)
        for case in range(150):
            base = _base(rng)
            strategies = {
                "s": _strategy(rng),
                "s2": _strategy(rng),
            }
            rules = _rules(rng, list(strategies))
            with self.subTest(case=case):
                self.assert_parity(base, rules, strategies)


if __name__ == "__main__":
    unittest.main(verbosity=2)
