"""Smart auto-select scan path: probe matrix, latency and orchestration."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.services.zapret_probes import (  # noqa: E402
    build_result,
    evaluate_target_results,
)

COMPONENTS_ERROR: Exception | None = None
RuntimeDiagnostics = None
_parse_ping_latency = None
try:
    from zapret_zen.services.components import _parse_ping_latency
    from zapret_zen.services.runtime_diagnostics import RuntimeDiagnostics
except Exception as error:  # pragma: no cover - depends on the environment
    COMPONENTS_ERROR = error


def _target(name: str, host: str, status: str, latency: float | None = None) -> tuple:
    return (
        {"name": name, "host": host, "type": "url", "url": f"https://{host}"},
        status,
        latency,
    )


class ProbeMatrixTests(unittest.TestCase):
    def test_target_results_carry_host_status_and_latency(self) -> None:
        aggregated = evaluate_target_results(
            [
                _target("A", "a.example", "ok", 12.5),
                _target("B", "b.example", "failed"),
                (
                    {"name": "I", "host": "info.example", "url": "", "informational": True},
                    "failed",
                ),
            ]
        )
        self.assertEqual(aggregated["passed_targets"], 1)
        self.assertEqual(aggregated["failed_targets"], ["B"])
        self.assertEqual(len(aggregated["target_results"]), 2)
        self.assertEqual(
            aggregated["target_results"][0],
            {
                "name": "A",
                "host": "a.example",
                "type": "url",
                "status": "ok",
                "latency_ms": 12.5,
            },
        )

    def test_two_tuple_entries_still_work(self) -> None:
        aggregated = evaluate_target_results(
            [({"name": "A", "host": "a.example", "type": "url"}, "ok")]
        )
        self.assertEqual(aggregated["passed_targets"], 1)
        self.assertIsNone(aggregated["target_results"][0]["latency_ms"])

    def test_build_result_passes_the_matrix_through(self) -> None:
        aggregated = evaluate_target_results([_target("A", "a.example", "ok", 5.0)])
        targets = [{"name": "A", "host": "a.example", "type": "url"}]
        result = build_result(aggregated, all_targets=targets, ws_mode="disabled")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["target_results"][0]["host"], "a.example")

    def test_timeout_dns_451_and_missing_latency_are_kept_as_target_facts(self) -> None:
        aggregated = evaluate_target_results(
            [
                _target("Timeout", "timeout.example", "failed"),
                _target("DNS", "dns.example", "failed"),
                _target("Blocked", "blocked.example", "blocked", 20.0),
                _target("NoLatency", "ok.example", "ok"),
            ]
        )
        self.assertEqual(aggregated["failed_targets"], ["Timeout", "DNS"])
        self.assertEqual(aggregated["blocked_targets"], ["Blocked"])
        self.assertEqual(aggregated["passed_targets"], 1)
        self.assertIsNone(aggregated["target_results"][0]["latency_ms"])
        result = build_result(
            aggregated,
            all_targets=[],
            ws_mode="disabled",
        )
        self.assertEqual(result["status"], "error")
        self.assertIn("failed targets: Timeout, DNS", result["error"])
        self.assertIn("explicitly blocked (HTTP 451): Blocked", result["error"])


@unittest.skipIf(COMPONENTS_ERROR is not None, f"components are unavailable: {COMPONENTS_ERROR}")
class PingLatencyTests(unittest.TestCase):
    def test_parses_common_outputs(self) -> None:
        self.assertEqual(_parse_ping_latency("time=12ms"), 12.0)
        self.assertEqual(_parse_ping_latency("time=0.045 ms"), 0.04)
        self.assertEqual(_parse_ping_latency("время=15мс"), 15.0)
        self.assertEqual(_parse_ping_latency("time<1ms"), 0.5)

    def test_returns_none_without_a_time(self) -> None:
        self.assertIsNone(_parse_ping_latency("Destination host unreachable"))
        self.assertIsNone(_parse_ping_latency(""))


class _Settings:
    def __init__(self, **values: object) -> None:
        self.values = {
            "selected_zapret_general": "s0|a.bat",
            "zapret_ipset_mode": "loaded",
            "zapret_game_filter_mode": "tcpudp",
            "zapret_udp_exclude_ports": "51820",
            "youtube_ws_mode": "disabled",
        }
        self.values.update(values)
        self.updates: list[dict] = []

    def get(self) -> SimpleNamespace:
        return SimpleNamespace(**self.values)

    def update(self, **changes: object) -> SimpleNamespace:
        self.updates.append(dict(changes))
        self.values.update(changes)
        return self.get()


OPTIONS = [
    {"id": "s0|a.bat", "name": "a.bat", "bundle": "", "bundle_id": "s0"},
    {"id": "s1|b.bat", "name": "b.bat", "bundle": "Extra", "bundle_id": "s1"},
    {"id": "s2|c.bat", "name": "c.bat", "bundle": "", "bundle_id": "s2"},
]

TARGETS = [
    {"name": "A", "host": "a.example", "type": "url", "url": "https://a.example"},
    {"name": "B", "host": "b.example", "type": "url", "url": "https://b.example"},
    {"name": "C", "host": "c.example", "type": "url", "url": "https://c.example"},
    {"name": "DNS", "host": "1.1.1.1", "type": "ping"},
]

COVERAGE = {
    "s0|a.bat": {"a.example": 20.0, "b.example": 10.0},
    "s1|b.bat": {"b.example": 5.0, "c.example": 5.0},
    "s2|c.bat": {"c.example": 30.0},
}


@unittest.skipIf(COMPONENTS_ERROR is not None, f"diagnostics are unavailable: {COMPONENTS_ERROR}")
class SmartAutoselectRunnerTests(unittest.TestCase):
    def _diagnostics(
        self,
        *,
        coverage: dict[str, dict[str, float]] | None = None,
        stop_after: int | None = None,
        running: bool = False,
        raise_for: str | None = None,
        batch: bool = True,
        loaded_targets: list[dict] | None = None,
        options: list[dict] | None = None,
    ):
        settings = _Settings()
        stops: list[str] = []
        starts: list[str] = []
        checked: list[str] = []
        coverage = COVERAGE if coverage is None else coverage
        counter = {"n": 0}

        def check_fn(general_id, **kwargs):
            checked.append(general_id)
            counter["n"] += 1
            if general_id == raise_for:
                raise RuntimeError("probe crashed")
            self.assertTrue(kwargs.get("measure"))
            self.assertEqual(kwargs.get("ipset_mode"), "loaded")
            self.assertEqual(kwargs.get("game_mode"), "tcpudp")
            hits = coverage.get(general_id, {})
            results = []
            for target in kwargs.get("targets", []):
                host = str(target.get("host", ""))
                latency = hits.get(host)
                results.append(
                    {
                        "name": target.get("name", ""),
                        "host": host,
                        "type": target.get("type", "url"),
                        "status": "ok" if latency is not None else "failed",
                        "latency_ms": latency,
                    }
                )
            return {
                "status": "ok" if hits else "error",
                "error": "" if hits else "failed",
                "target_results": results,
            }

        def stop_callback() -> bool:
            if stop_after is None:
                return False
            return counter["n"] >= stop_after

        diagnostics = RuntimeDiagnostics(
            SimpleNamespace(log=lambda *a, **k: None),
            settings,
            stop_component=lambda component_id: stops.append(component_id),
            start_component=lambda component_id: starts.append(component_id),
            is_image_running=lambda exe: running,
            list_zapret_generals=lambda: [
                dict(option) for option in (OPTIONS if options is None else options)
            ],
            load_standard_test_targets=lambda: [
                dict(target) for target in (TARGETS if loaded_targets is None else loaded_targets)
            ],
            run_batch_connectivity_check=check_fn if batch else None,
            reset_batch_state=lambda: None,
            set_diagnostic_override=lambda enabled: None,
            get_youtube_ws_mode=lambda: "disabled",
            begin_youtube_ws_session=lambda mode=None: "disabled",
            end_youtube_ws_session=lambda: None,
        )
        return diagnostics, settings, stops, starts, checked, stop_callback

    def test_full_scan_builds_base_and_greedy_rules(self) -> None:
        diagnostics, settings, _stops, _starts, checked, _stop = self._diagnostics()
        progress: list[tuple[int, int, str]] = []
        rows: list[dict] = []
        report = diagnostics.run_smart_autoselect(
            progress_callback=lambda current, total, name: progress.append((current, total, name)),
            result_callback=rows.append,
        )
        self.assertEqual(checked, [option["id"] for option in OPTIONS])
        self.assertEqual(len(progress), 3)
        self.assertEqual(len(rows), 3)
        self.assertEqual(report["status"], "ok")
        self.assertFalse(report["cancelled"])
        # s0 and s1 both cover two domains; s1 wins on average latency.
        self.assertEqual(report["base_strategy_id"], "s1|b.bat")
        self.assertEqual(report["base_covered"], ["b.example", "c.example"])
        self.assertEqual(report["uncovered"], [])
        self.assertEqual(report["rules"], [
            {
                "id": "smart-1",
                "enabled": True,
                "hostlist": ["a.example"],
                "strategy_id": "s0|a.bat",
                "sections": [],
            }
        ])
        self.assertEqual(report["domains"], ["a.example", "b.example", "c.example"])
        self.assertEqual(report["domains_count"], 3)
        self.assertEqual(report["covered_count"], 3)
        # The runner never persists: it restores the diagnostic snapshot.
        self.assertEqual(settings.values["selected_zapret_general"], "s0|a.bat")
        self.assertTrue(any("selected_zapret_general" in update for update in settings.updates))

    def test_youtube_redirect_is_not_required_when_ws_is_active_on_windows(self) -> None:
        from zapret_zen.services import runtime_diagnostics

        targets = [
            {
                "name": "YouTubeVideoRedirect",
                "host": "redirector.googlevideo.com",
                "type": "url",
                "url": "https://redirector.googlevideo.com/generate_204",
            },
            {
                "name": "A",
                "host": "a.example",
                "type": "url",
                "url": "https://a.example",
            },
        ]
        diagnostics, _settings, _stops, _starts, _checked, _stop = self._diagnostics(
            loaded_targets=targets
        )
        diagnostics._get_youtube_ws_mode = lambda: "ws-disorder"
        with mock.patch.object(runtime_diagnostics.platform, "IS_POSIX", False):
            chosen, domains = diagnostics._smart_domain_targets(targets)
        self.assertEqual(domains, ["a.example"])
        self.assertEqual([target["host"] for target in chosen], ["a.example"])

    def test_youtube_redirect_stays_required_on_posix_where_ws_profile_is_dropped(self) -> None:
        from zapret_zen.services import runtime_diagnostics

        targets = [
            {
                "name": "YouTubeVideoRedirect",
                "host": "redirector.googlevideo.com",
                "type": "url",
                "url": "https://redirector.googlevideo.com/generate_204",
            },
            {
                "name": "A",
                "host": "a.example",
                "type": "url",
                "url": "https://a.example",
            },
        ]
        diagnostics, _settings, _stops, _starts, _checked, _stop = self._diagnostics(
            loaded_targets=targets
        )
        diagnostics._get_youtube_ws_mode = lambda: "ws-disorder"
        with mock.patch.object(runtime_diagnostics.platform, "IS_POSIX", True):
            chosen, domains = diagnostics._smart_domain_targets(targets)
        self.assertEqual(domains, ["googlevideo.com", "a.example"])
        self.assertEqual(
            [target["host"] for target in chosen], ["googlevideo.com", "a.example"]
        )

    def test_real_video_probe_is_preferred_over_short_http_target(self) -> None:
        from zapret_zen.services.zapret_probes import apply_youtube_ws_signal

        targets = [
            {
                "name": "YouTubeVideoRedirect",
                "host": "redirector.googlevideo.com",
                "type": "url",
                "url": "https://redirector.googlevideo.com/generate_204",
            },
            {
                "name": "A",
                "host": "a.example",
                "type": "url",
                "url": "https://a.example",
            },
        ]
        prepared = apply_youtube_ws_signal(targets, ws_mode="disabled", posix=False)
        diagnostics, _settings, _stops, _starts, _checked, _stop = self._diagnostics()
        chosen, domains = diagnostics._smart_domain_targets(prepared)
        by_domain = {target["host"]: target for target in chosen}
        self.assertEqual(domains, ["googlevideo.com", "a.example"])
        self.assertEqual(by_domain["googlevideo.com"]["type"], "ws-probe")

    def test_canonical_service_domains_are_routed(self) -> None:
        from zapret_zen.services.smart_autoselect import routing_domain

        self.assertEqual(routing_domain("www.youtube.com"), "youtube.com")
        self.assertEqual(routing_domain("redirector.googlevideo.com"), "googlevideo.com")
        self.assertEqual(routing_domain("updates.discord.com"), "discord.com")
        self.assertEqual(routing_domain("gateway.discord.media"), "discord.media")
        self.assertEqual(routing_domain("www.ovhcloud.com"), "www.ovhcloud.com")
        self.assertEqual(routing_domain("1.1.1.1"), "")

    def test_windows_only_loss_marks_strategy_degraded_but_still_usable(self) -> None:
        diagnostics, _settings, _stops, _starts, _checked, _stop = self._diagnostics(
            coverage={
                "s0|a.bat": {"a.example": 10.0},
                "s1|b.bat": {"a.example": 20.0, "b.example": 5.0},
            }
        )
        base_check = diagnostics._run_batch_connectivity_check

        def check_fn(general_id, **kwargs):
            outcome = base_check(general_id, **kwargs)
            if general_id == "s1|b.bat":
                outcome["engine_warnings"] = [
                    "Windows-only argument dropped for nfqws2: --wf-tcp-empty=1"
                ]
            return outcome

        diagnostics._run_batch_connectivity_check = check_fn
        report = diagnostics.run_smart_autoselect()
        by_id = {row["id"]: row for row in report["matrix"]}
        self.assertEqual(by_id["s1|b.bat"]["status"], "degraded")
        self.assertTrue(by_id["s1|b.bat"]["degraded"])
        self.assertIn("--wf-tcp-empty=1", by_id["s1|b.bat"]["warnings"][0])
        # The clean strategy wins the base despite lower coverage; the degraded
        # one is only used as a fallback route for the missing domain.
        self.assertEqual(report["base_strategy_id"], "s0|a.bat")
        self.assertEqual(
            [rule["strategy_id"] for rule in report["rules"]], ["s1|b.bat"]
        )
        self.assertEqual(report["rules"][0]["hostlist"], ["b.example"])

    def test_benign_ws_warning_does_not_degrade_a_strategy(self) -> None:
        from zapret_zen.services.engine_warnings import windows_only_losses

        self.assertEqual(
            windows_only_losses(
                ["youtube ws mode 'ws-disorder' is Windows-only and is not applied to nfqws2"]
            ),
            (),
        )
        self.assertEqual(
            windows_only_losses(
                [
                    "--wf-raw-part is Windows-only and cannot be reduced to ports: --wf-raw-part=x",
                    "Windows-only argument dropped for nfqws2: --wf-udp-empty=1",
                    "unknown argument kept as is: --dpi-desync=split2",
                ]
            ),
            (
                "--wf-raw-part is Windows-only and cannot be reduced to ports: --wf-raw-part=x",
                "Windows-only argument dropped for nfqws2: --wf-udp-empty=1",
            ),
        )

    def test_full_coverage_produces_no_rules(self) -> None:
        diagnostics, _settings, _stops, _starts, _checked, _stop = self._diagnostics(
            coverage={
                "s0|a.bat": {"a.example": 1.0, "b.example": 1.0, "c.example": 1.0},
                "s1|b.bat": {},
                "s2|c.bat": {},
            }
        )
        report = diagnostics.run_smart_autoselect()
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["rules"], [])
        self.assertEqual(report["uncovered"], [])
        self.assertEqual(report["covered_count"], 3)

    def test_no_working_strategy_is_reported_without_rules(self) -> None:
        diagnostics, _settings, _stops, _starts, _checked, _stop = self._diagnostics(coverage={})
        report = diagnostics.run_smart_autoselect()
        self.assertEqual(report["status"], "no_working_strategy")
        self.assertIsNone(report["base_strategy_id"])
        self.assertEqual(report["rules"], [])
        self.assertEqual(
            report["uncovered"], ["a.example", "b.example", "c.example"]
        )

    def test_cancelled_scan_keeps_partial_matrix_and_does_not_apply(self) -> None:
        diagnostics, settings, _stops, _starts, checked, stop_callback = self._diagnostics(stop_after=1)
        report = diagnostics.run_smart_autoselect(stop_callback=stop_callback)
        self.assertEqual(checked, ["s0|a.bat"])
        self.assertEqual(report["status"], "cancelled")
        self.assertTrue(report["cancelled"])
        self.assertFalse(report["applied"])
        self.assertEqual(report["rules"], [])
        self.assertEqual(len(report["matrix"]), 1)
        self.assertEqual(settings.values["selected_zapret_general"], "s0|a.bat")

    def test_a_failing_probe_does_not_abort_the_scan(self) -> None:
        diagnostics, _settings, _stops, _starts, checked, _stop = self._diagnostics(
            raise_for="s1|b.bat"
        )
        rows: list[dict] = []
        report = diagnostics.run_smart_autoselect(result_callback=rows.append)
        self.assertEqual(checked, [option["id"] for option in OPTIONS])
        self.assertEqual(report["status"], "ok")
        failed = next(row for row in report["matrix"] if row["id"] == "s1|b.bat")
        self.assertEqual(failed["status"], "error")
        self.assertIn("probe crashed", failed["error"])
        self.assertEqual(len(rows), 3)

    def test_scan_without_a_batch_check_reports_an_error(self) -> None:
        diagnostics, _settings, _stops, _starts, _checked, _stop = self._diagnostics(batch=False)
        report = diagnostics.run_smart_autoselect()
        self.assertEqual(report["status"], "error")
        self.assertIn("Batch connectivity check", report["error"])
        self.assertEqual(report["matrix"], [])

    def test_only_unique_routable_domains_are_scanned(self) -> None:
        diagnostics, _settings, _stops, _starts, checked, _stop = self._diagnostics(
            loaded_targets=[
                {"name": "A", "host": "A.Example", "type": "url"},
                {"name": "A2", "host": "https://a.example/path", "type": "url"},
                {"name": "Info", "host": "info.example", "type": "url", "informational": True},
                {"name": "IP", "host": "1.1.1.1", "type": "url"},
            ]
        )
        report = diagnostics.run_smart_autoselect()
        self.assertEqual(report["domains"], ["a.example"])
        self.assertEqual(report["domains_count"], 1)
        self.assertEqual(len(checked), len(OPTIONS))

    def test_engine_failure_and_all_failed_probe_have_distinct_statuses(self) -> None:
        diagnostics, _settings, _stops, _starts, _checked, _stop = self._diagnostics(
            coverage={"s0|a.bat": {"a.example": 1.0, "b.example": 1.0, "c.example": 1.0},
                      "s1|b.bat": {"b.example": 5.0, "c.example": 5.0},
                      "s2|c.bat": {}}
        )
        rows: list[dict] = []
        report = diagnostics.run_smart_autoselect(result_callback=rows.append)
        statuses = {row["id"]: row["status"] for row in report["matrix"]}
        self.assertEqual(statuses["s2|c.bat"], "error")
        self.assertEqual(report["base_strategy_id"], "s0|a.bat")

    def test_running_engine_is_restarted_after_the_scan(self) -> None:
        diagnostics, _settings, stops, starts, _checked, _stop = self._diagnostics(running=True)
        diagnostics.run_smart_autoselect()
        self.assertIn("zapret", stops)
        self.assertIn("zapret", starts)

    def test_broken_and_profileless_scripts_are_skipped_with_warning(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        good = root / "good.bat"
        broken = root / "broken.bat"
        empty = root / "empty.bat"
        good.write_text('"%BIN%nfqws2" --filter-tcp=443 --name=ok\n', encoding="utf-8")
        broken.write_text("@echo off\necho hello\n", encoding="utf-8")
        empty.write_text('"%BIN%nfqws2"\n', encoding="utf-8")
        options = [
            {"id": "s0|good.bat", "name": "good.bat", "bundle": "", "bundle_id": "s0", "path": str(good)},
            {"id": "s1|broken.bat", "name": "broken.bat", "bundle": "", "bundle_id": "s1", "path": str(broken)},
            {"id": "s2|empty.bat", "name": "empty.bat", "bundle": "", "bundle_id": "s2", "path": str(empty)},
        ]
        diagnostics, _settings, _stops, _starts, checked, _stop = self._diagnostics(
            options=options,
            coverage={"s0|good.bat": {"a.example": 1.0, "b.example": 1.0, "c.example": 1.0}},
        )
        warnings: list[tuple] = []
        diagnostics.logging = SimpleNamespace(
            log=lambda level, message, **fields: warnings.append((level, message, fields))
        )
        rows: list[dict] = []
        report = diagnostics.run_smart_autoselect(result_callback=rows.append)
        self.assertEqual(checked, ["s0|good.bat"])
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["base_strategy_id"], "s0|good.bat")
        self.assertEqual(len(report["matrix"]), 3)
        by_id = {row["id"]: row for row in report["matrix"]}
        for bad_id in ("s1|broken.bat", "s2|empty.bat"):
            self.assertEqual(by_id[bad_id]["status"], "error")
            self.assertIn(
                "missing, unparsable or has no profile", by_id[bad_id]["error"]
            )
        self.assertEqual(
            sum(1 for level, _message, _fields in warnings if level == "warning"), 2
        )

    def test_partial_failure_marks_only_failed_domains_uncovered(self) -> None:
        diagnostics, _settings, _stops, _starts, _checked, _stop = self._diagnostics(
            coverage={"s0|a.bat": {"a.example": 10.0, "b.example": 20.0}}
        )
        report = diagnostics.run_smart_autoselect()
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["base_covered"], ["a.example", "b.example"])
        self.assertEqual(report["uncovered"], ["c.example"])

    def test_malformed_target_results_are_ignored(self) -> None:
        diagnostics, _settings, _stops, _starts, _checked, _stop = self._diagnostics()
        option = {"id": "s0|a.bat", "name": "a.bat", "bundle": "", "bundle_id": "s0"}
        scan, row = diagnostics._smart_scan_from_outcome(
            option,
            {"status": "ok", "target_results": "not-a-list"},
            ["a.example", "b.example"],
            0,
        )
        self.assertEqual(scan.status, "error")
        self.assertEqual(scan.covered, frozenset())
        self.assertEqual(row["covered"], [])
        scan, row = diagnostics._smart_scan_from_outcome(
            option,
            {
                "status": "ok",
                "target_results": [
                    "junk",
                    None,
                    {"host": "a.example", "status": "ok", "latency_ms": "bad"},
                    {"host": "b.example", "status": "ok"},
                ],
            },
            ["a.example", "b.example"],
            0,
        )
        self.assertEqual(scan.status, "ok")
        self.assertEqual(scan.covered, frozenset({"a.example", "b.example"}))
        self.assertEqual(scan.latencies, {})
        self.assertIsNone(row["average_latency_ms"])


if __name__ == "__main__":
    unittest.main()
