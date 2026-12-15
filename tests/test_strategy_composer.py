"""Routing composer: argv shape, ordering and validation.

Pure unit tests: no Qt, no certifi, no engine binary. The fixtures mirror the
real ``general.bat`` layout (globals → template ``i`` → template ``h`` →
profiles) so the byte-for-byte promise for "no rules" is checked on realistic
input.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from dataclasses import asdict  # noqa: E402

from zapret_zen.domain.models import AppSettings  # noqa: E402
from zapret_zen.domain.routing import (  # noqa: E402
    RoutingRule,
    normalize_hosts,
    normalize_rules,
    reorder_items,
    rules_to_mappings,
)
from zapret_zen.services.strategy_composer import (  # noqa: E402
    compose,
    compose_with_report,
    strategy_sections,
    validate_rules,
)

BASE = [
    "--wf-tcp-out=80,443,2053",
    "--wf-udp-out=443,50000-50100",
    "--qnum=200",
    "--lua-init=@base/blobs.lua",
    "--template=i",
    "--ipset-exclude=lists/ipset-exclude.txt",
    "--new",
    "--template=h",
    "--hostlist-exclude=lists/list-exclude.txt",
    "--import=i",
    "--new",
    "--name=Domain TLS",
    "--filter-tcp=80,443",
    "--hostlist=lists/list-general.txt",
    "--payload=tls_client_hello",
    "--lua-desync=multisplit:pos=1",
    "--new",
    "--name=Domain Quic",
    "--filter-udp=443",
    "--hostlist=lists/list-general.txt",
    "--payload=quic_initial",
    "--lua-desync=fake:blob=quic_google",
]

ROUTE = [
    "--wf-tcp-out=443,8443",
    "--qnum=250",
    "--lua-init=@route/extra.lua",
    "--blob=route_blob:0xAB",
    "--template=h",
    "--hostlist-exclude=lists/list-exclude.txt",
    "--new",
    "--name=Youtube",
    "--filter-tcp=443",
    "--import=h",
    "--hostlist=lists/list-google.txt",
    "--payload=tls_client_hello",
    "--lua-desync=multisplit:pos=1:seqovl=681",
]

TWO_PROFILES = [
    "--qnum=200",
    "--name=TCP",
    "--filter-tcp=443",
    "--hostlist=lists/list-general.txt",
    "--lua-desync=multisplit:pos=1",
    "--new",
    "--name=UDP",
    "--filter-udp=443",
    "--hostlist=lists/list-general.txt",
    "--lua-desync=fake",
]

STRATEGIES = {
    "base|general.bat": BASE,
    "netzapret|Universal V14.bat": ROUTE,
    "base|two.bat": TWO_PROFILES,
}


def _rule(rule_id: str, hosts: list[str], strategy: str, **kwargs: object) -> dict:
    payload = {
        "id": rule_id,
        "enabled": True,
        "hostlist": hosts,
        "strategy_id": strategy,
        "sections": [],
    }
    payload.update(kwargs)
    return payload


def _new_split(argv: list[str]) -> list[list[str]]:
    chunks: list[list[str]] = []
    current: list[str] = []
    for arg in argv:
        if arg == "--new":
            chunks.append(current)
            current = []
        else:
            current.append(arg)
    chunks.append(current)
    return chunks


class SettingsModelTests(unittest.TestCase):
    def test_routing_rules_default_to_an_empty_list(self) -> None:
        self.assertEqual(AppSettings().routing_rules, [])
        self.assertEqual(AppSettings().routing_revision, 0)

    def test_route_mappings_survive_asdict(self) -> None:
        settings = AppSettings(
            routing_rules=[
                _rule("yt", ["Googlevideo.com"], "base|general.bat"),
            ]
        )
        payload = asdict(settings)
        self.assertEqual(payload["routing_rules"][0]["id"], "yt")
        self.assertEqual(payload["routing_rules"][0]["hostlist"], ["Googlevideo.com"])
        # asdict output is the exact object SettingsManager writes.
        self.assertEqual(list(payload)[-1], "routing_settings")
        self.assertEqual(payload["routing_config"], None)
        self.assertIn("routing_rules", payload)


class NoRulesTests(unittest.TestCase):
    def test_no_rules_returns_the_same_argv(self) -> None:
        self.assertEqual(compose(BASE, [], STRATEGIES), BASE)

    def test_none_and_junk_rules_are_ignored(self) -> None:
        self.assertEqual(compose(BASE, None, STRATEGIES), BASE)
        self.assertEqual(compose(BASE, "not-a-list", STRATEGIES), BASE)
        self.assertEqual(compose(BASE, [1, "x", None], STRATEGIES), BASE)

    def test_disabled_rule_is_not_applied(self) -> None:
        rules = [_rule("yt", ["googlevideo.com"], "base|general.bat", enabled=False)]
        result = compose_with_report(BASE, rules, STRATEGIES)
        self.assertEqual(result.argv, BASE)
        self.assertEqual(result.applied, [])


class OrderingTests(unittest.TestCase):
    def test_route_profile_is_inserted_before_base_profiles(self) -> None:
        rules = [_rule("yt", ["googlevideo.com"], "base|general.bat")]
        argv = compose(BASE, rules, STRATEGIES)
        self.assertNotEqual(argv, BASE)
        route_index = argv.index("--name=routing:yt")
        base_index = argv.index("--name=Domain TLS")
        self.assertLess(route_index, base_index)
        # Global setup stays in front of every profile.
        self.assertLess(argv.index("--lua-init=@base/blobs.lua"), route_index)

    def test_rules_keep_the_user_order(self) -> None:
        rules = [
            _rule("narrow", ["a.example"], "base|general.bat"),
            _rule("wide", ["b.example"], "base|general.bat"),
        ]
        argv = compose(BASE, rules, STRATEGIES)
        self.assertLess(
            argv.index("--name=routing:narrow"), argv.index("--name=routing:wide")
        )
        self.assertLess(
            argv.index("--name=routing:wide"), argv.index("--name=Domain TLS")
        )

    def test_each_route_profile_targets_its_own_domains(self) -> None:
        rules = [
            _rule("narrow", ["a.example", "b.example"], "base|general.bat"),
            _rule("wide", ["c.example"], "base|general.bat"),
        ]
        argv = compose(BASE, rules, STRATEGIES)
        chunks = _new_split(argv)
        narrow = next(chunk for chunk in chunks if "--name=routing:narrow" in chunk)
        wide = next(chunk for chunk in chunks if "--name=routing:wide" in chunk)
        self.assertIn("--hostlist-domains=a.example,b.example", narrow)
        self.assertIn("--hostlist-domains=c.example", wide)


class CaptureAndGlobalsTests(unittest.TestCase):
    def test_capture_ports_are_unioned_once(self) -> None:
        rules = [_rule("yt", ["googlevideo.com"], "netzapret|Universal V14.bat")]
        argv = compose(BASE, rules, STRATEGIES)
        tcp = [arg for arg in argv if arg.startswith("--wf-tcp-out=")]
        udp = [arg for arg in argv if arg.startswith("--wf-udp-out=")]
        self.assertEqual(len(tcp), 1)
        self.assertEqual(len(udp), 1)
        self.assertEqual(tcp[0], "--wf-tcp-out=80,443,2053,8443")
        self.assertIn("--wf-udp-out=443,50000-50100", udp)

    def test_single_qnum_and_base_value_wins(self) -> None:
        rules = [_rule("yt", ["googlevideo.com"], "netzapret|Universal V14.bat")]
        argv = compose(BASE, rules, STRATEGIES)
        qnums = [arg for arg in argv if arg.startswith("--qnum=")]
        self.assertEqual(qnums, ["--qnum=200"])

    def test_route_globals_are_merged_by_identity(self) -> None:
        rules = [_rule("yt", ["googlevideo.com"], "netzapret|Universal V14.bat")]
        argv = compose(BASE, rules, STRATEGIES)
        self.assertEqual(argv.count("--lua-init=@base/blobs.lua"), 1)
        self.assertEqual(argv.count("--lua-init=@route/extra.lua"), 1)
        self.assertEqual(argv.count("--blob=route_blob:0xAB"), 1)

    def test_unmergeable_route_global_is_warned_and_dropped(self) -> None:
        strategies = {
            "base|general.bat": BASE,
            "extra|odd.bat": ["--ctrack-disable=0", *ROUTE],
        }
        rules = [_rule("yt", ["googlevideo.com"], "extra|odd.bat")]
        result = compose_with_report(BASE, rules, strategies)
        self.assertNotIn("--ctrack-disable=0", result.argv)
        codes = [issue.code for issue in result.warnings]
        self.assertIn("dropped-global", codes)


class DomainsTests(unittest.TestCase):
    def test_duplicate_domains_are_routed_by_the_first_rule(self) -> None:
        rules = [
            _rule("first", ["shared.example"], "base|general.bat"),
            _rule("second", ["shared.example", "own.example"], "base|general.bat"),
        ]
        result = compose_with_report(BASE, rules, STRATEGIES)
        self.assertEqual(result.applied, ["first", "second"])
        first = next(
            chunk for chunk in _new_split(result.argv) if "--name=routing:first" in chunk
        )
        second = next(
            chunk for chunk in _new_split(result.argv) if "--name=routing:second" in chunk
        )
        self.assertIn("--hostlist-domains=shared.example", first)
        self.assertIn("--hostlist-domains=own.example", second)
        self.assertNotIn("--hostlist-domains=shared.example,own.example", second)

    def test_invalid_domain_is_skipped_but_valid_one_survives(self) -> None:
        rules = [_rule("mixed", ["http://bad/example", "good.example"], "base|general.bat")]
        result = compose_with_report(BASE, rules, STRATEGIES)
        self.assertIn("--hostlist-domains=good.example", result.argv)
        self.assertIn("invalid-domain", [issue.code for issue in result.warnings])

    def test_hostlist_normalization(self) -> None:
        self.assertEqual(
            normalize_hosts(["Example.COM", ".dot.example", "example.com", "", "# c"]),
            ("example.com", "dot.example"),
        )
        self.assertEqual(normalize_hosts("a.example, b.example\nc.example"),
                         ("a.example", "b.example", "c.example"))


class ValidationTests(unittest.TestCase):
    def test_empty_hostlist_is_an_error(self) -> None:
        rules = [_rule("empty", [], "base|general.bat")]
        result = compose_with_report(BASE, rules, STRATEGIES)
        self.assertEqual(result.argv, BASE)
        self.assertIn("empty-hostlist", [issue.code for issue in result.skipped])

    def test_unknown_strategy_is_an_error(self) -> None:
        rules = [_rule("bad", ["x.example"], "gone|nope.bat")]
        result = compose_with_report(BASE, rules, STRATEGIES)
        self.assertEqual(result.argv, BASE)
        issues = validate_rules(normalize_rules(rules), STRATEGIES)
        self.assertEqual(issues[0].code, "unknown-strategy")

    def test_rejected_rule_does_not_claim_domains_or_emit_duplicate_warnings(self) -> None:
        rules = [
            _rule("broken", ["a.example"], "gone|nope.bat"),
            _rule("valid", ["a.example"], "base|general.bat"),
        ]
        result = compose_with_report(BASE, rules, STRATEGIES)
        self.assertEqual(result.applied, ["valid"])
        self.assertIn("unknown-strategy", [issue.code for issue in result.skipped])
        self.assertNotIn(
            "duplicate-domain",
            [issue.code for issue in result.warnings if issue.rule_id == "valid"],
        )
        self.assertIn("--hostlist-domains=a.example", result.argv)

    def test_duplicate_rule_ids_keep_the_first_rule(self) -> None:
        rules = [
            _rule("same", ["a.example"], "base|general.bat"),
            _rule("same", ["b.example"], "base|general.bat"),
        ]
        result = compose_with_report(BASE, rules, STRATEGIES)
        self.assertEqual(result.applied, ["same"])
        self.assertIn("duplicate-id", [issue.code for issue in result.skipped])
        self.assertIn("--hostlist-domains=a.example", result.argv)
        self.assertNotIn("--hostlist-domains=b.example", result.argv)

    def test_duplicate_rule_objects_are_reported_and_the_first_wins(self) -> None:
        rules = [
            RoutingRule(id="same", hostlist=("a.example",), strategy_id="base|general.bat"),
            RoutingRule(id="same", hostlist=("b.example",), strategy_id="base|general.bat"),
        ]
        result = compose_with_report(BASE, rules, STRATEGIES)
        self.assertIn("duplicate-id", [issue.code for issue in result.skipped])
        self.assertEqual(result.applied, ["same"])
        self.assertIn("--hostlist-domains=a.example", result.argv)

    def test_normalize_rules_generates_ids_and_keeps_unknown_fields_out(self) -> None:
        rules = normalize_rules(
            [
                {"hostlist": ["a.example"], "strategy_id": "s"},
                {"id": "x", "hostlist": ["b.example"], "strategy_id": "s"},
                {"id": "x", "hostlist": ["c.example"], "strategy_id": "s"},
            ]
        )
        self.assertEqual([rule.id for rule in rules], ["route-1", "x", "x"])
        self.assertEqual(
            rules_to_mappings(rules)[1],
            {
                "id": "x",
                "enabled": True,
                "hostlist": ["b.example"],
                "strategy_id": "s",
                "sections": [],
            },
        )


class ReorderTests(unittest.TestCase):
    def test_move_down_compensates_for_the_removed_row(self) -> None:
        self.assertEqual(reorder_items(["a", "b", "c"], [0], 3), ["b", "c", "a"])

    def test_move_up_lands_before_the_target(self) -> None:
        self.assertEqual(reorder_items(["a", "b", "c"], [2], 0), ["c", "a", "b"])

    def test_target_past_the_end_appends(self) -> None:
        self.assertEqual(reorder_items(["a", "b", "c"], [1], 99), ["a", "c", "b"])

    def test_invalid_source_is_ignored(self) -> None:
        self.assertEqual(reorder_items(["a", "b"], [5], 1), ["a", "b"])
        self.assertEqual(reorder_items([], [0], 0), [])


class SectionsTests(unittest.TestCase):
    def test_sections_pick_one_profile(self) -> None:
        rules = [
            _rule(
                "quic-only",
                ["video.example"],
                "base|two.bat",
                sections=["udp:443"],
            )
        ]
        argv = compose(BASE, rules, STRATEGIES)
        self.assertIn("--name=routing:quic-only", argv)
        chunk = next(
            chunk
            for chunk in _new_split(argv)
            if "--name=routing:quic-only" in chunk
        )
        self.assertIn("--filter-udp=443", chunk)
        self.assertNotIn("--filter-tcp=443", chunk)

    def test_unknown_section_is_an_error(self) -> None:
        rules = [
            _rule("tls", ["x.example"], "base|two.bat", sections=["l7:stun"])
        ]
        result = compose_with_report(BASE, rules, STRATEGIES)
        self.assertEqual(result.argv, BASE)
        self.assertIn("unknown-section", [issue.code for issue in result.skipped])

    def test_strategy_sections_lists_filter_ids(self) -> None:
        self.assertEqual(
            strategy_sections(TWO_PROFILES), ["443", "tcp:443", "udp:443"]
        )


class TemplatesAndFiltersTests(unittest.TestCase):
    def test_include_lists_are_replaced_and_excludes_kept(self) -> None:
        rules = [_rule("yt", ["googlevideo.com"], "netzapret|Universal V14.bat")]
        argv = compose(BASE, rules, STRATEGIES)
        chunk = next(
            chunk for chunk in _new_split(argv) if "--name=routing:yt" in chunk
        )
        self.assertIn("--hostlist-domains=googlevideo.com", chunk)
        self.assertNotIn("--hostlist=lists/list-google.txt", chunk)
        self.assertIn("--hostlist-exclude=lists/list-exclude.txt", chunk)

    def test_route_template_is_expanded_in_place_of_import(self) -> None:
        rules = [_rule("yt", ["googlevideo.com"], "netzapret|Universal V14.bat")]
        argv = compose(BASE, rules, STRATEGIES)
        chunk = next(
            chunk for chunk in _new_split(argv) if "--name=routing:yt" in chunk
        )
        self.assertNotIn("--import=h", chunk)
        self.assertIn("--hostlist-exclude=lists/list-exclude.txt", chunk)

    def test_missing_template_is_warned(self) -> None:
        strategies = {
            "base|general.bat": BASE,
            "orphan|odd.bat": [
                "--qnum=200",
                "--name=P",
                "--filter-tcp=443",
                "--import=missing",
                "--lua-desync=multisplit:pos=1",
            ],
        }
        rules = [_rule("orphan", ["x.example"], "orphan|odd.bat")]
        result = compose_with_report(BASE, rules, strategies)
        self.assertIn("unresolved-import", [issue.code for issue in result.warnings])
        self.assertNotIn("--import=missing", result.argv)


class BaseShapeTests(unittest.TestCase):
    def test_base_without_parsable_profile_is_left_alone(self) -> None:
        base = ["--wf-tcp-out=443", "--qnum=200"]
        rules = [_rule("x", ["x.example"], "base|general.bat")]
        result = compose_with_report(base, rules, STRATEGIES)
        self.assertEqual(result.argv, base)
        self.assertIn("base-has-no-profile", [issue.code for issue in result.warnings])

    def test_base_with_global_only_chunk_gets_routes_in_the_first_profile(self) -> None:
        base = [
            "--qnum=200",
            "--lua-init=@x.lua",
            "--new",
            "--name=Base",
            "--filter-tcp=443",
            "--hostlist=lists/list-general.txt",
            "--lua-desync=multisplit:pos=1",
        ]
        strategies = {
            "base|general.bat": BASE,
            "one|profile.bat": [
                "--qnum=200",
                "--name=One",
                "--filter-tcp=443",
                "--hostlist=lists/list-general.txt",
                "--lua-desync=multisplit:pos=1",
            ],
        }
        rules = [_rule("yt", ["googlevideo.com"], "one|profile.bat")]
        argv = compose(base, rules, strategies)
        self.assertEqual(argv.count("--qnum=200"), 1)
        chunks = _new_split(argv)
        self.assertEqual(len(chunks), 2)
        self.assertIn("--name=routing:yt", chunks[0])
        self.assertIn("--name=Base", chunks[1])


if __name__ == "__main__":
    unittest.main()
