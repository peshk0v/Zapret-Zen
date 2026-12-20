"""Smart auto-select: normalization, base pick, greedy cover and rule shape.

Pure unit tests: no Qt, no engine binary. The rule-shape test goes through
``RoutingRule.from_mapping`` so the produced mappings are checked against the
real settings loader instead of a copy of its expectations.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.domain.routing import RoutingRule, merge_smart_rules  # noqa: E402
from zapret_zen.services.smart_autoselect import (  # noqa: E402
    SmartRoute,
    SmartSelection,
    StrategyScan,
    is_routable_domain,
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
    error: str = "",
) -> StrategyScan:
    return StrategyScan(
        strategy_id=strategy_id,
        order=order,
        covered=frozenset(covered),
        latencies=latencies or {},
        status=status,
        error=error,
    )


class NormalizeDomainTests(unittest.TestCase):
    def test_url_is_reduced_to_host(self) -> None:
        self.assertEqual(normalize_domain("https://Example.COM/watch?v=1"), "example.com")

    def test_host_with_port(self) -> None:
        self.assertEqual(normalize_domain("example.com:8443"), "example.com")

    def test_url_with_port(self) -> None:
        self.assertEqual(normalize_domain("http://cdn.example.org:443/path"), "cdn.example.org")

    def test_trailing_dot(self) -> None:
        self.assertEqual(normalize_domain("example.com."), "example.com")

    def test_uppercase_and_whitespace(self) -> None:
        self.assertEqual(normalize_domain("  Googlevideo.COM "), "googlevideo.com")

    def test_ipv4_literal_is_rejected(self) -> None:
        self.assertEqual(normalize_domain("192.168.1.1"), "")
        self.assertEqual(normalize_domain("10.0.0.1:443"), "")

    def test_ipv6_literal_is_rejected(self) -> None:
        self.assertEqual(normalize_domain("2001:db8::1"), "")
        self.assertEqual(normalize_domain("[2001:db8::1]"), "")
        self.assertEqual(normalize_domain("[2001:db8::1]:443"), "")
        self.assertEqual(normalize_domain("http://[2001:db8::1]/"), "")

    def test_empty_and_garbage(self) -> None:
        self.assertEqual(normalize_domain(""), "")
        self.assertEqual(normalize_domain("   "), "")
        self.assertEqual(normalize_domain("localhost"), "")
        self.assertEqual(normalize_domain("bad domain"), "")
        self.assertEqual(normalize_domain("-leading.example"), "")
        self.assertEqual(normalize_domain("double..dots"), "")
        self.assertEqual(normalize_domain("example.c0m-"), "")

    def test_punycode_is_accepted(self) -> None:
        self.assertEqual(normalize_domain("xn--80ak6aa92e.com"), "xn--80ak6aa92e.com")
        self.assertEqual(normalize_domain("XN--P1AI.XN--P1ACF"), "xn--p1ai.xn--p1acf")

    def test_underscore_label_is_rejected_predictably(self) -> None:
        self.assertEqual(normalize_domain("_dmarc.example.com"), "")

    def test_is_routable_matches_normalize(self) -> None:
        self.assertTrue(is_routable_domain("https://a.example/x"))
        self.assertFalse(is_routable_domain("127.0.0.1"))


class BaseSelectionTests(unittest.TestCase):
    def test_base_is_the_scan_with_max_coverage(self) -> None:
        scans = [
            _scan("small", 0, ["a.example"]),
            _scan("big", 1, ["a.example", "b.example", "c.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.base_strategy_id, "big")
        self.assertEqual(result.base_covered, ("a.example", "b.example", "c.example"))

    def test_domains_outside_all_domains_do_not_count(self) -> None:
        scans = [
            _scan("wide", 0, ["a.example", "x.example", "y.example"]),
            _scan("tight", 1, ["a.example", "b.example"]),
        ]
        result = select_smart(scans, all_domains=["a.example", "b.example"])
        self.assertEqual(result.base_strategy_id, "tight")

    def test_tie_broken_by_lower_average_latency(self) -> None:
        scans = [
            _scan("slow", 0, ["a.example", "b.example"], {"a.example": 300, "b.example": 300}),
            _scan("fast", 1, ["a.example", "b.example"], {"a.example": 100, "b.example": 100}),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.base_strategy_id, "fast")
        self.assertAlmostEqual(result.average_latency or 0, 100.0)

    def test_tie_falls_back_to_order_without_latencies(self) -> None:
        scans = [
            _scan("second", 1, ["a.example", "b.example"]),
            _scan("first", 0, ["a.example", "b.example"]),
        ]
        self.assertEqual(select_smart(scans, all_domains=DOMAINS).base_strategy_id, "first")

    def test_tie_with_partial_latencies_uses_only_measured_domains(self) -> None:
        scans = [
            _scan("partial", 0, ["a.example", "b.example"], {"a.example": 10}),
            _scan("full", 1, ["a.example", "b.example"], {"a.example": 40, "b.example": 40}),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.base_strategy_id, "partial")
        self.assertAlmostEqual(result.average_latency or 0, 10.0)

    def test_scan_without_any_latency_loses_to_measured_scan(self) -> None:
        scans = [
            _scan("unmeasured", 0, ["a.example", "b.example"]),
            _scan("measured", 1, ["a.example", "b.example"], {"b.example": 500}),
        ]
        self.assertEqual(select_smart(scans, all_domains=DOMAINS).base_strategy_id, "measured")

    def test_tie_broken_by_strategy_id_is_deterministic(self) -> None:
        scans = [
            _scan("zebra", 0, ["a.example"]),
            _scan("alpha", 0, ["a.example"]),
        ]
        self.assertEqual(select_smart(scans, all_domains=DOMAINS).base_strategy_id, "alpha")

    def test_error_scan_can_not_be_base(self) -> None:
        scans = [
            _scan("broken", 0, ["a.example", "b.example", "c.example"], status="error", error="boom"),
            _scan("alive", 1, ["a.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.base_strategy_id, "alive")
        self.assertNotIn("broken", [rule.strategy_id for rule in result.rules])

    def test_invalid_latencies_are_ignored(self) -> None:
        scans = [
            _scan(
                "noisy",
                0,
                ["a.example", "b.example"],
                {"a.example": float("nan"), "b.example": -5.0},
            ),
            _scan("clean", 1, ["a.example", "b.example"], {"a.example": 20, "b.example": 20}),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.base_strategy_id, "clean")


class GreedyCoverTests(unittest.TestCase):
    def test_largest_marginal_contribution_wins_and_only_missing_is_assigned(
        self,
    ) -> None:
        scans = [
            _scan("base", 0, ["a.example", "b.example"]),
            _scan("partial", 1, ["a.example", "c.example"]),
            _scan("wide", 2, ["c.example", "d.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.base_strategy_id, "base")
        self.assertEqual(
            result.rules,
            (SmartRoute("wide", ("c.example", "d.example"), None),),
        )
        # "wide" also covers "a.example" and "d.example", but only the still
        # uncovered domains are routed; "a.example" stays on the base strategy.
        self.assertNotIn("a.example", result.rules[0].domains)

    def test_multiple_rules_follow_greedy_order(self) -> None:
        scans = [
            _scan("base", 0, ["a.example", "b.example"]),
            _scan("two", 1, ["a.example", "c.example"]),
            _scan("one", 2, ["d.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.base_strategy_id, "base")
        self.assertEqual([rule.strategy_id for rule in result.rules], ["two", "one"])
        self.assertEqual(result.rules[0].domains, ("c.example",))
        self.assertEqual(result.rules[1].domains, ("d.example",))
        self.assertEqual(result.covered_count, 4)
        self.assertEqual(result.uncovered, ())

    def test_rule_tie_broken_by_marginal_latency_then_order(self) -> None:
        scans = [
            _scan("base", 0, ["a.example", "b.example", "c.example"]),
            _scan("slow", 1, ["c.example", "d.example"], {"d.example": 90}),
            _scan("fast", 2, ["c.example", "e.example"], {"e.example": 10}),
        ]
        result = select_smart(scans, all_domains=DOMAINS + ["e.example"])
        self.assertEqual([rule.strategy_id for rule in result.rules], ["fast", "slow"])
        self.assertEqual(result.rules[0].average_latency, 10)
        self.assertEqual(result.rules[1].average_latency, 90)

    def test_rule_tie_without_latencies_falls_back_to_order(self) -> None:
        scans = [
            _scan("base", 0, ["a.example"]),
            _scan("later", 5, ["b.example"]),
            _scan("earlier", 3, ["c.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual([rule.strategy_id for rule in result.rules], ["earlier", "later"])

    def test_measured_rule_beats_unmeasured_rule(self) -> None:
        scans = [
            _scan("base", 0, ["a.example", "b.example", "c.example"]),
            _scan("unmeasured", 1, ["c.example", "e.example"]),
            _scan("measured", 2, ["c.example", "d.example"], {"d.example": 500}),
        ]
        result = select_smart(scans, all_domains=DOMAINS + ["e.example"])
        self.assertEqual(result.base_strategy_id, "base")
        self.assertEqual(result.rules[0].strategy_id, "measured")

    def test_domains_inside_a_rule_keep_all_domains_order(self) -> None:
        scans = [
            _scan("base", 0, ["a.example", "b.example", "c.example"]),
            _scan("rest", 1, ["e.example", "b.example", "d.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS + ["e.example"])
        self.assertEqual(result.rules[0].domains, ("d.example", "e.example"))

    def test_uncoverable_domains_go_to_uncovered(self) -> None:
        scans = [
            _scan("base", 0, ["a.example"]),
            _scan("other", 1, ["b.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.uncovered, ("c.example", "d.example"))
        self.assertEqual(result.base_covered, ("a.example",))
        self.assertEqual(result.covered_count, 2)
        self.assertEqual(result.all_domains_count, 4)


class StatusTests(unittest.TestCase):
    def test_full_coverage_has_no_rules(self) -> None:
        scans = [_scan("base", 0, DOMAINS, {domain: 50 for domain in DOMAINS})]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.rules, ())
        self.assertEqual(result.uncovered, ())
        self.assertEqual(result.to_routing_rules(), [])
        self.assertEqual(result.covered_count, result.all_domains_count)

    def test_no_working_strategy(self) -> None:
        scans = [
            _scan("broken", 0, ["a.example"], status="error"),
            _scan("empty", 1, []),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.status, "no_working_strategy")
        self.assertIsNone(result.base_strategy_id)
        self.assertIsNone(result.average_latency)
        self.assertEqual(result.base_covered, ())
        self.assertEqual(result.rules, ())
        self.assertEqual(result.uncovered, tuple(DOMAINS))
        self.assertEqual(result.covered_count, 0)

    def test_cancelled_keeps_partial_selection(self) -> None:
        scans = [
            _scan("base", 0, ["a.example", "b.example"]),
            _scan("other", 1, ["c.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS, cancelled=True)
        self.assertEqual(result.status, "cancelled")
        self.assertTrue(result.cancelled)
        self.assertEqual(result.base_strategy_id, "base")
        self.assertEqual([rule.strategy_id for rule in result.rules], ["other"])
        self.assertEqual(result.uncovered, ("d.example",))

    def test_cancelled_without_scans(self) -> None:
        result = select_smart([], all_domains=DOMAINS, cancelled=True)
        self.assertEqual(result.status, "cancelled")
        self.assertIsNone(result.base_strategy_id)
        self.assertEqual(result.uncovered, tuple(DOMAINS))

    def test_empty_inputs(self) -> None:
        result = select_smart([], all_domains=[])
        self.assertEqual(result.status, "no_working_strategy")
        self.assertEqual(result.all_domains_count, 0)
        self.assertEqual(result.scanned, ())
        self.assertEqual(result.to_routing_rules(), [])

    def test_cancelled_scan_status_is_not_a_base(self) -> None:
        scans = [
            _scan("cancelled-one", 0, DOMAINS, status="cancelled"),
            _scan("ok-one", 1, ["a.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.base_strategy_id, "ok-one")


class InputHandlingTests(unittest.TestCase):
    def test_duplicate_strategy_ids_keep_the_first(self) -> None:
        scans = [
            _scan("same", 0, ["a.example"]),
            _scan("same", 1, ["a.example", "b.example", "c.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.scanned, ("same",))
        self.assertEqual(result.base_covered, ("a.example",))
        self.assertEqual(result.uncovered, ("b.example", "c.example", "d.example"))

    def test_domains_are_normalized_and_deduped_in_input_order(self) -> None:
        scans = [_scan("base", 0, ["https://B.example/", "b.example", "c.example."])]
        result = select_smart(
            scans,
            all_domains=[
                "A.example",
                "b.example",
                "https://A.example/",
                "",
                "9.9.9.9",
                "C.example.",
            ],
        )
        self.assertEqual(result.base_covered, ("b.example", "c.example"))
        self.assertEqual(result.uncovered, ("a.example",))
        self.assertEqual(result.all_domains_count, 3)
        self.assertEqual(result.covered_count, 2)

    def test_covered_values_are_normalized(self) -> None:
        scans = [_scan("base", 0, ["HTTP://WWW.Example.COM/x", "www.example.com:443"])]
        self.assertEqual(
            select_smart(scans, all_domains=["www.example.com"]).base_covered,
            ("www.example.com",),
        )

    def test_negative_and_nan_latencies_do_not_affect_average(self) -> None:
        scans = [
            _scan(
                "base",
                0,
                ["a.example", "b.example"],
                {"a.example": float("nan"), "b.example": 40.0},
            )
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertAlmostEqual(result.average_latency or 0, 40.0)

    def test_latency_of_uncovered_domain_is_ignored(self) -> None:
        scans = [_scan("base", 0, ["a.example"], {"zzz.example": 1.0, "a.example": 30.0})]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertAlmostEqual(result.average_latency or 0, 30.0)

    def test_identical_input_gives_identical_output(self) -> None:
        scans = [
            _scan("s1", 0, ["a.example", "b.example"]),
            _scan("s2", 1, ["b.example", "c.example"]),
            _scan("s3", 2, ["c.example", "d.example"]),
        ]
        first = select_smart(scans, all_domains=DOMAINS)
        again = select_smart(list(scans), all_domains=list(DOMAINS))
        unsorted = select_smart(list(reversed(scans)), all_domains=DOMAINS)
        self.assertEqual(first, again)
        self.assertEqual(first.to_routing_rules(), again.to_routing_rules())
        self.assertEqual(unsorted.base_strategy_id, first.base_strategy_id)
        self.assertEqual(unsorted.base_covered, first.base_covered)
        self.assertEqual(unsorted.rules, first.rules)
        self.assertEqual(unsorted.uncovered, first.uncovered)
        self.assertEqual(unsorted.to_routing_rules(), first.to_routing_rules())


class RoutingRulesTests(unittest.TestCase):
    def test_rule_mapping_shape_matches_routing_rule(self) -> None:
        scans = [
            _scan("base", 0, ["a.example", "b.example"]),
            _scan("two", 1, ["a.example", "c.example"]),
            _scan("last", 2, ["d.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        self.assertEqual(result.base_strategy_id, "base")
        rules = result.to_routing_rules()
        self.assertEqual(
            rules,
            [
                {
                    "id": "smart-1",
                    "enabled": True,
                    "hostlist": ["c.example"],
                    "strategy_id": "two",
                    "sections": [],
                },
                {
                    "id": "smart-2",
                    "enabled": True,
                    "hostlist": ["d.example"],
                    "strategy_id": "last",
                    "sections": [],
                },
            ],
        )
        for mapping in rules:
            parsed = RoutingRule.from_mapping(mapping)
            self.assertTrue(parsed.id.startswith("smart-"))
            self.assertTrue(parsed.enabled)
            self.assertEqual(parsed.sections, ())
            self.assertEqual(parsed.hostlist, tuple(mapping["hostlist"]))
            self.assertEqual(parsed.to_mapping(), mapping)

    def test_no_duplicate_domains_across_rules(self) -> None:
        scans = [
            _scan("base", 0, ["a.example", "b.example"]),
            _scan("first", 1, ["a.example", "c.example"]),
            _scan("second", 2, ["b.example", "d.example"]),
        ]
        result = select_smart(scans, all_domains=DOMAINS)
        routed = [domain for rule in result.rules for domain in rule.domains]
        self.assertEqual(len(routed), len(set(routed)))
        self.assertEqual(routed, ["c.example", "d.example"])
        self.assertEqual(result.covered_count, 4)

    def test_base_strategy_is_not_a_rule(self) -> None:
        scans = [
            _scan("base", 0, ["a.example", "b.example"]),
            _scan("extra", 1, ["c.example"]),
        ]
        rules = select_smart(scans, all_domains=DOMAINS).to_routing_rules()
        self.assertEqual([rule["strategy_id"] for rule in rules], ["extra"])

    def test_selection_defaults_are_stable_for_direct_construction(self) -> None:
        empty = SmartSelection(
            status="no_working_strategy",
            cancelled=False,
            base_strategy_id=None,
            base_covered=(),
            rules=(),
            uncovered=("a.example",),
            scanned=(),
            average_latency=None,
        )
        self.assertEqual(empty.covered_count, 0)
        self.assertEqual(empty.all_domains_count, 1)
        self.assertEqual(empty.to_routing_rules(), [])


class MergeSmartRulesTests(unittest.TestCase):
    def test_repeated_runs_keep_stable_smart_ids_and_preserve_manual_rules(self) -> None:
        existing = [
            {
                "id": "manual",
                "enabled": True,
                "hostlist": ["manual.example"],
                "strategy_id": "manual-strategy",
                "sections": [],
            },
            {
                "id": "smart-5",
                "enabled": True,
                "hostlist": ["a.example"],
                "strategy_id": "first",
                "sections": [],
            },
        ]
        generated = [
            {
                "id": "smart-1",
                "enabled": True,
                "hostlist": ["a.example", "manual.example"],
                "strategy_id": "first",
                "sections": [],
            },
            {
                "id": "smart-2",
                "enabled": True,
                "hostlist": ["b.example"],
                "strategy_id": "second",
                "sections": [],
            },
        ]
        merged = merge_smart_rules(existing, generated)
        self.assertEqual([rule["id"] for rule in merged], ["manual", "smart-5", "smart-2"])
        self.assertEqual(merged[1]["hostlist"], ["a.example"])
        self.assertEqual(merged[2]["strategy_id"], "second")

        again = merge_smart_rules(merged, generated)
        self.assertEqual(again, merged)

    def test_generated_id_colliding_with_manual_rule_is_renumbered(self) -> None:
        existing = [
            {
                "id": "custom",
                "enabled": True,
                "hostlist": ["manual.example"],
                "strategy_id": "manual-strategy",
                "sections": [],
            }
        ]
        generated = [
            {
                "id": "custom",
                "enabled": True,
                "hostlist": ["a.example"],
                "strategy_id": "first",
                "sections": [],
            }
        ]
        merged = merge_smart_rules(existing, generated)
        self.assertEqual([rule["id"] for rule in merged], ["custom", "smart-1"])
        self.assertEqual(merged[1]["strategy_id"], "first")


if __name__ == "__main__":
    unittest.main()
