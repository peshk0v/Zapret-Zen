from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from zapret_zen.services import platform_compat as platform
from zapret_zen.services.logging_service import LoggingManager
from zapret_zen.services.settings import SettingsManager
from zapret_zen.services.engine_warnings import windows_only_losses
from zapret_zen.services.smart_autoselect import (
    StrategyScan,
    normalize_domain,
    routing_domain,
    select_smart,
)
from zapret_zen.services.strategy_parser import parse_strategy_text
from zapret_zen.services.zapret_probes import (
    apply_youtube_ws_signal,
    is_youtube_related_target,
)
from zapret_zen.services.zapret_v2_state import (
    is_youtube_redirect_target,
    normalize_youtube_ws_mode,
    youtube_ws_active,
    youtube_ws_effective,
)


def _strategy_is_launchable(option: dict[str, str]) -> bool:
    """A strategy script must exist, parse and define at least one profile."""
    raw_path = str(option.get("path", "") or "").strip()
    if not raw_path:
        return True
    path = Path(raw_path)
    if not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    root = path.parent
    sep = os.sep
    variables = {
        "%~dp0": f"{root}{sep}",
        "%CD%": str(root),
        "%BIN%": f"{root / 'bin'}{sep}",
        "%LISTS%": f"{root / 'lists'}{sep}",
        "%LUA%": f"{root / 'lua'}{sep}",
    }
    command = parse_strategy_text(text, variables)
    return bool(command and command.argv)


class RuntimeDiagnostics:
    """Connectivity checks, test targets, diagnostic runtime management."""

    def __init__(
        self,
        logging: LoggingManager,
        settings: SettingsManager,
        stop_component: Callable[[str], Any],
        start_component: Callable[[str], Any],
        is_image_running: Callable[[str], bool],
        list_zapret_generals: Callable[[], list[dict[str, str]]],
        load_standard_test_targets: Callable[[], list[dict[str, str]]],
        run_connectivity_check: Callable[..., dict[str, object]] | None = None,
        run_batch_connectivity_check: Callable[..., dict[str, object]] | None = None,
        reset_batch_state: Callable[[], None] | None = None,
        set_diagnostic_override: Callable[[bool], None] | None = None,
        get_youtube_ws_mode: Callable[[], str] | None = None,
        begin_youtube_ws_session: Callable[[str | None], str] | None = None,
        end_youtube_ws_session: Callable[[], None] | None = None,
        routing_summary: Callable[[], dict[str, object]] | None = None,
    ) -> None:
        self.logging = logging
        self.settings = settings
        self._stop_component = stop_component
        self._start_component = start_component
        self._is_image_running = is_image_running
        self._list_zapret_generals = list_zapret_generals
        self._load_standard_test_targets = load_standard_test_targets
        self._run_connectivity_check = run_connectivity_check
        self._run_batch_connectivity_check = run_batch_connectivity_check
        self._reset_batch_state = reset_batch_state
        self._set_diagnostic_override = set_diagnostic_override
        self._get_youtube_ws_mode = get_youtube_ws_mode
        self._begin_youtube_ws_session = begin_youtube_ws_session
        self._end_youtube_ws_session = end_youtube_ws_session
        self._routing_summary = routing_summary
        self._diagnostic_runtime_override = False

    # --- Youtube WS -------------------------------------------------------
    # Режим WS фиксируется на весь прогон: YoutubeVideoRedirect становится
    # информационным, а YouTube-сигналом служит видеопроба. Иначе стратегии
    # сравнивались бы на разных наборах таргетов.
    def current_youtube_ws_mode(self) -> str:
        if self._get_youtube_ws_mode is None:
            return normalize_youtube_ws_mode(getattr(self.settings.get(), "youtube_ws_mode", ""))
        return str(self._get_youtube_ws_mode() or "")

    def begin_youtube_ws_session(self, mode: str | None = None) -> str:
        if self._begin_youtube_ws_session is None:
            return self.current_youtube_ws_mode()
        return str(self._begin_youtube_ws_session(mode) or "")

    def end_youtube_ws_session(self) -> None:
        if self._end_youtube_ws_session is not None:
            self._end_youtube_ws_session()

    def apply_youtube_ws_metadata(self, result: dict[str, object]) -> dict[str, object]:
        mode = self.current_youtube_ws_mode()
        result.setdefault("youtube_ws_mode", mode)
        result.setdefault("youtube_ws_active", youtube_ws_effective(mode, posix=platform.IS_POSIX))
        result.setdefault("skipped_targets", list(result.get("skipped_targets", []) or []))
        result.setdefault("informational_targets", list(result.get("informational_targets", []) or []))
        return result

    def is_youtube_ws_active(self) -> bool:
        return youtube_ws_effective(
            self.current_youtube_ws_mode(), posix=platform.IS_POSIX
        )

    def _set_runtime_override(self, value: bool) -> None:
        self._diagnostic_runtime_override = value
        if self._set_diagnostic_override is not None:
            self._set_diagnostic_override(value)

    def capture_diagnostic_settings(self) -> dict[str, object]:
        settings = self.settings.get()
        return {
            "selected_zapret_general": settings.selected_zapret_general,
            "zapret_ipset_mode": settings.zapret_ipset_mode,
            "zapret_game_filter_mode": settings.zapret_game_filter_mode,
            "zapret_udp_exclude_ports": settings.zapret_udp_exclude_ports,
        }

    def restore_diagnostic_settings(self, snapshot: dict[str, object]) -> None:
        self.settings.update(
            selected_zapret_general=str(snapshot.get("selected_zapret_general", "") or ""),
            zapret_ipset_mode=str(snapshot.get("zapret_ipset_mode", "loaded") or "loaded"),
            zapret_game_filter_mode=str(snapshot.get("zapret_game_filter_mode", "disabled") or "disabled"),
            zapret_udp_exclude_ports=str(snapshot.get("zapret_udp_exclude_ports", "51820") or "51820"),
        )

    def prepare_diagnostic_runtime(self, *, general_id: str, ipset_mode: str, game_mode: str) -> bool:
        original_running = self._is_image_running(platform.ENGINE_EXE)
        if original_running:
            self._stop_component("zapret")
        self.settings.update(
            selected_zapret_general=general_id,
            zapret_ipset_mode=ipset_mode,
            zapret_game_filter_mode=game_mode,
        )
        return original_running

    def auto_select_working_general(self) -> dict[str, object] | None:
        options = self._list_zapret_generals()
        if not options:
            return None
        original = str(self.settings.get().selected_zapret_general or "")
        # Режим WS фиксируется на весь автовыбор: иначе YouTubeVideoRedirect
        # мог бы попасть в ранжирование по-разному у разных стратегий.
        self.begin_youtube_ws_session()
        try:
            return self._auto_select_with_ws(options, original)
        finally:
            self.end_youtube_ws_session()

    def _auto_select_with_ws(
        self,
        options: list[dict[str, str]],
        original: str,
    ) -> dict[str, object] | None:
        best_result: dict[str, object] | None = None
        for option in options:
            outcome = self._run_general_connectivity_check(option["id"])
            if best_result is None or int(outcome.get("passed_targets", 0)) > int(best_result.get("passed_targets", 0)):
                best_result = self.apply_youtube_ws_metadata({
                    "id": option["id"],
                    "status": outcome["status"],
                    "passed_targets": outcome.get("passed_targets", 0),
                    "total_targets": outcome.get("total_targets", 0),
                })
            if outcome["status"] == "ok":
                self._stop_component("zapret")
                self.logging.log("info", "Auto-selected zapret general", general=option["id"])
                return self.apply_youtube_ws_metadata({
                    "id": option["id"],
                    "status": "ok",
                    "passed_targets": outcome.get("passed_targets", 0),
                    "total_targets": outcome.get("total_targets", 0),
                })
            self._stop_component("zapret")
        if best_result is not None and best_result.get("id"):
            self.settings.update(selected_zapret_general=str(best_result["id"]))
            return best_result
        self.settings.update(selected_zapret_general=original)
        return None

    def _smart_domain_targets(
        self, targets: list[dict[str, str]]
    ) -> tuple[list[dict[str, str]], list[str]]:
        """One target per routable routing domain; IP/ping-only targets dropped.

        Smart routing works with ``--hostlist-domains``, so a target without a
        DNS name cannot become a route. The base strategy is scored on the same
        domain set to keep the matrix and the rules consistent.

        Поддомены YouTube/Discord сводятся к каноническим доменам сервиса
        (``youtube.com``, ``googlevideo.com``, ``discord.com``,
        ``discord.media``). Если на один домен есть и короткий HTTP-таргет, и
        реальная видеопроба (``ws-probe``), выбирается видеопроба: короткий
        ответ страницы не доказывает, что поток идёт.
        """
        chosen: dict[str, dict[str, str]] = {}
        ws_active = self.is_youtube_ws_active()
        for target in targets:
            if bool(target.get("informational")):
                continue
            host = str(target.get("host") or target.get("url") or "")
            if ws_active and is_youtube_redirect_target(
                str(target.get("name") or ""), host
            ):
                continue
            domain = routing_domain(host)
            if not domain:
                continue
            copy = dict(target)
            copy["host"] = domain
            existing = chosen.get(domain)
            if existing is None:
                chosen[domain] = copy
            elif str(copy.get("type", "")) == "ws-probe" and str(
                existing.get("type", "")
            ) != "ws-probe":
                chosen[domain] = copy
        return list(chosen.values()), list(chosen)

    def _smart_scan_from_outcome(
        self,
        option: dict[str, str],
        outcome: dict[str, object],
        domains: list[str],
        order: int,
    ) -> tuple[StrategyScan, dict[str, object]]:
        domain_set = set(domains)
        covered: set[str] = set()
        latencies: dict[str, float] = {}
        target_results = [
            item
            for item in (outcome.get("target_results") or [])
            if isinstance(item, dict)
        ]
        for item in target_results:
            if not isinstance(item, dict) or str(item.get("status", "")) != "ok":
                continue
            domain = routing_domain(str(item.get("host") or ""))
            if domain not in domain_set:
                continue
            covered.add(domain)
            latency = item.get("latency_ms")
            if (
                isinstance(latency, (int, float))
                and not isinstance(latency, bool)
                and float(latency) >= 0
            ):
                latencies[domain] = float(latency)
        window_losses = windows_only_losses(outcome.get("engine_warnings"))
        # Partial failures are per-domain facts; only a scan that produced no
        # target results at all (engine did not start) is unusable. A strategy
        # that lost Windows-only arguments started and covered some domains but
        # is not fully working, so it is ranked as degraded.
        if not target_results:
            status = "error"
        elif window_losses:
            status = "degraded"
        else:
            status = "ok"
        scan = StrategyScan(
            strategy_id=str(option.get("id", "")),
            order=order,
            covered=frozenset(covered),
            latencies=latencies,
            status=status,
            error=str(outcome.get("error", "") or ""),
        )
        covered_ordered = [domain for domain in domains if domain in covered]
        measured = [latencies[domain] for domain in covered_ordered if domain in latencies]
        row: dict[str, object] = {
            "id": str(option.get("id", "")),
            "name": str(option.get("name", "") or ""),
            "bundle": str(option.get("bundle", "") or ""),
            "status": "degraded" if status == "degraded" else str(outcome.get("status", "") or ""),
            "degraded": status == "degraded",
            "warnings": list(window_losses),
            "error": str(outcome.get("error", "") or ""),
            "covered": covered_ordered,
            "covered_count": len(covered_ordered),
            "average_latency_ms": round(sum(measured) / len(measured), 1) if measured else None,
            "latency_ms": {domain: latencies[domain] for domain in covered_ordered if domain in latencies},
        }
        return scan, row

    def run_smart_autoselect(
        self,
        *,
        ipset_mode: str | None = None,
        game_mode: str | None = None,
        progress_callback: Callable[..., Any] | None = None,
        result_callback: Callable[[dict[str, object]], None] | None = None,
        stop_callback: Callable[[], bool] | None = None,
    ) -> dict[str, object]:
        """Scan every strategy over the target domains and build a route plan.

        The engine is started once per strategy, so this is a full scan: unlike
        ``auto_select_working_general`` it never stops at the first success.
        Settings are restored afterwards; the caller applies the returned
        selection (UI process), which keeps cancellation side-effect free.
        """
        options = list(self._list_zapret_generals())
        settings = self.settings.get()
        ipset_mode = str(ipset_mode or settings.zapret_ipset_mode or "loaded")
        game_mode = str(game_mode or settings.zapret_game_filter_mode or "tcpudp")
        targets = self._load_standard_test_targets()
        ws_mode = self.current_youtube_ws_mode()
        # Видеопроба добавляется к YouTube-целям (и настоящая, а не короткий
        # HTTP) ещё до выбора доменов, чтобы game filter не считался
        # покрывающим YouTube по generate_204. Без YouTube-целей лишний домен
        # googlevideo.com в матрицу не попадает.
        if any(is_youtube_related_target(target) for target in targets):
            staged_targets = apply_youtube_ws_signal(
                targets, ws_mode=ws_mode, posix=platform.IS_POSIX
            )
        else:
            staged_targets = targets
        domain_targets, domains = self._smart_domain_targets(staged_targets)
        if not options:
            return {
                "status": "error",
                "error": "No strategies available",
                "matrix": [],
                "rules": [],
                "uncovered": [],
                "domains": domains,
            }
        if not domains:
            return {
                "status": "error",
                "error": "No routable domains in the test targets",
                "matrix": [],
                "rules": [],
                "uncovered": [],
                "domains": [],
            }

        snapshot = self.capture_diagnostic_settings()
        original_running = self._is_image_running(platform.ENGINE_EXE)
        check_fn = self._run_batch_connectivity_check
        if check_fn is None:
            return {
                "status": "error",
                "error": "Batch connectivity check is unavailable",
                "matrix": [],
                "rules": [],
                "uncovered": [],
                "domains": domains,
            }
        scans: list[StrategyScan] = []
        matrix: list[dict[str, object]] = []
        cancelled = False
        self.begin_youtube_ws_session()
        try:
            self._set_runtime_override(True)
            if original_running:
                self._stop_component("zapret")
            total = len(options)
            for index, option in enumerate(options, start=1):
                if stop_callback is not None and stop_callback():
                    cancelled = True
                    break
                general_id = str(option.get("id", ""))
                if progress_callback is not None:
                    progress_callback(
                        index, total, str(option.get("name") or general_id)
                    )
                if not _strategy_is_launchable(option):
                    message = "strategy script is missing, unparsable or has no profile"
                    self.logging.log(
                        "warning",
                        "Smart auto-select skipped invalid strategy",
                        strategy=general_id,
                        error=message,
                    )
                    outcome = {
                        "status": "error",
                        "error": message,
                        "target_results": [],
                    }
                    scan, row = self._smart_scan_from_outcome(
                        option, outcome, domains, index - 1
                    )
                    scans.append(scan)
                    matrix.append(row)
                    if result_callback is not None:
                        result_callback(row)
                    continue
                try:
                    outcome = check_fn(
                        general_id,
                        ipset_mode=ipset_mode,
                        game_mode=game_mode,
                        targets=domain_targets,
                        stop_callback=stop_callback,
                        measure=True,
                    )
                except Exception as error:  # noqa: BLE001 - one strategy must not stop the scan
                    self.logging.log(
                        "warning",
                        "Smart auto-select strategy failed",
                        strategy=general_id,
                        error=str(error),
                    )
                    outcome = {"status": "error", "error": str(error), "target_results": []}
                if outcome is None or str(outcome.get("status", "")) == "cancelled":
                    cancelled = True
                    break
                scan, row = self._smart_scan_from_outcome(
                    option, outcome, domains, index - 1
                )
                scans.append(scan)
                matrix.append(row)
                if result_callback is not None:
                    result_callback(row)
        finally:
            self._stop_component("zapret")
            self._set_runtime_override(False)
            self.end_youtube_ws_session()
            self.restore_diagnostic_settings(snapshot)
            if self._reset_batch_state is not None:
                self._reset_batch_state()
            if original_running and str(snapshot.get("selected_zapret_general") or ""):
                self._start_component("zapret")

        selection = select_smart(scans, all_domains=domains, cancelled=cancelled)
        base_option = next(
            (
                option
                for option in options
                if str(option.get("id", "")) == selection.base_strategy_id
            ),
            {},
        )
        return {
            "status": selection.status,
            "cancelled": selection.cancelled,
            "applied": False,
            "base_strategy_id": selection.base_strategy_id,
            "base_name": str(base_option.get("name", "") or ""),
            "base_bundle": str(base_option.get("bundle", "") or ""),
            "base_covered": list(selection.base_covered),
            "rules": selection.to_routing_rules(),
            "uncovered": list(selection.uncovered),
            "domains": domains,
            "scanned": list(selection.scanned),
            "strategies_total": len(options),
            "covered_count": selection.covered_count,
            "domains_count": len(domains),
            "average_latency_ms": (
                round(selection.average_latency, 1)
                if selection.average_latency is not None
                else None
            ),
            "ipset_mode": ipset_mode,
            "game_mode": game_mode,
            "matrix": matrix,
            "targets_total": len(domain_targets),
        }

    def run_single_general_diagnostic(
        self,
        general_id: str,
        *,
        ipset_mode: str = "loaded",
        game_mode: str = "tcpudp",
        progress_callback: Callable | None = None,
        stop_callback: Callable | None = None,
    ) -> dict[str, object]:
        options = {item["id"]: item for item in self._list_zapret_generals()}
        option = options.get(general_id)
        if option is None:
            return {"status": "error", "error": "general not found", "passed_targets": 0, "total_targets": 0}
        settings_snapshot = self.capture_diagnostic_settings()
        self._set_runtime_override(True)
        self.begin_youtube_ws_session()
        original_running = self.prepare_diagnostic_runtime(
            general_id=general_id,
            ipset_mode=ipset_mode,
            game_mode=game_mode,
        )
        try:
            outcome = self._run_general_connectivity_check(
                general_id,
                stop_callback=stop_callback,
                targets=self._load_standard_test_targets(),
                progress_callback=progress_callback,
            )
            return {
                "id": option["id"],
                "name": option["name"],
                "bundle": option["bundle"],
                "status": str(outcome["status"]),
                "error": str(outcome.get("error", "")),
                "passed_targets": int(outcome.get("passed_targets", 0)),
                "total_targets": int(outcome.get("total_targets", 0)),
                "failed_targets": list(outcome.get("failed_targets", []) or []),
                "skipped_targets": list(outcome.get("skipped_targets", []) or []),
                "informational_targets": list(outcome.get("informational_targets", []) or []),
                "youtube_ws_mode": outcome.get("youtube_ws_mode", self.current_youtube_ws_mode()),
                "youtube_ws_active": outcome.get("youtube_ws_active", self.is_youtube_ws_active()),
                "ipset_mode": ipset_mode,
                "game_mode": game_mode,
            }
        finally:
            self._stop_component("zapret")
            self.restore_diagnostic_settings(settings_snapshot)
            self._set_runtime_override(False)
            self.end_youtube_ws_session()
            if original_running and str(settings_snapshot.get("selected_zapret_general", "")):
                self._start_component("zapret")

    def run_general_diagnostic_batch(
        self,
        batch: list[dict[str, str]],
        *,
        targets: list[dict[str, str]] | None = None,
        progress_callback: Callable | None = None,
        result_callback: Callable | None = None,
        stop_callback: Callable | None = None,
    ) -> list[dict[str, object]]:
        options_map = {item["id"]: item for item in self._list_zapret_generals()}
        settings_snapshot = self.capture_diagnostic_settings()
        original_running = self._is_image_running(platform.ENGINE_EXE)
        results: list[dict[str, object]] = []
        targets = targets if targets else self._load_standard_test_targets()
        total = max(1, len(batch))
        check_fn = self._run_batch_connectivity_check or self._run_connectivity_check
        self.begin_youtube_ws_session()
        try:
            self._set_runtime_override(True)
            if original_running:
                self._stop_component("zapret")
            for index, entry in enumerate(batch, start=1):
                if stop_callback is not None and stop_callback():
                    break
                general_id = str(entry.get("general_id", "") or "").strip()
                ipset_mode = str(entry.get("ipset_mode", "loaded") or "loaded")
                game_mode = str(entry.get("game_mode", "tcpudp") or "tcpudp")
                option = options_map.get(general_id)
                if option is None:
                    result: dict[str, object] = {
                        "id": general_id,
                        "name": general_id,
                        "bundle": "",
                        "status": "error",
                        "error": "general not found",
                        "passed_targets": 0,
                        "total_targets": 0,
                        "failed_targets": [],
                        "skipped_targets": [],
                        "informational_targets": [],
                        "youtube_ws_mode": self.current_youtube_ws_mode(),
                        "youtube_ws_active": self.is_youtube_ws_active(),
                        "ipset_mode": ipset_mode,
                        "game_mode": game_mode,
                    }
                    results.append(result)
                    if progress_callback is not None:
                        progress_callback(index, total, general_id)
                    if result_callback is not None:
                        result_callback(result)
                    continue
                if progress_callback is not None:
                    progress_callback(index, total, option.get("name", general_id))
                outcome = check_fn(
                    general_id,
                    ipset_mode=ipset_mode,
                    game_mode=game_mode,
                    stop_callback=stop_callback,
                    targets=targets,
                )
                result = {
                    "id": option["id"],
                    "name": option["name"],
                    "bundle": option["bundle"],
                    "status": str(outcome["status"]),
                    "error": str(outcome.get("error", "")),
                    "passed_targets": int(outcome.get("passed_targets", 0)),
                    "total_targets": int(outcome.get("total_targets", 0)),
                    "failed_targets": list(outcome.get("failed_targets", []) or []),
                    "skipped_targets": list(outcome.get("skipped_targets", []) or []),
                    "informational_targets": list(outcome.get("informational_targets", []) or []),
                    "youtube_ws_mode": outcome.get("youtube_ws_mode", self.current_youtube_ws_mode()),
                    "youtube_ws_active": outcome.get("youtube_ws_active", self.is_youtube_ws_active()),
                    "ipset_mode": ipset_mode,
                    "game_mode": game_mode,
                }
                results.append(result)
                if result_callback is not None:
                    result_callback(result)
                if stop_callback is not None and stop_callback():
                    break
        finally:
            self._stop_component("zapret")
            self.restore_diagnostic_settings(settings_snapshot)
            self._set_runtime_override(False)
            self.end_youtube_ws_session()
            if original_running and str(settings_snapshot.get("selected_zapret_general", "")):
                self._start_component("zapret")
            if self._reset_batch_state is not None:
                self._reset_batch_state()
        return results

    def run_general_diagnostics(
        self,
        progress_callback: Callable | None = None,
        stop_callback: Callable | None = None,
    ) -> list[dict[str, str]]:
        options = self._list_zapret_generals()
        if not options:
            return []
        settings_snapshot = self.capture_diagnostic_settings()
        original_running = self._is_image_running(platform.ENGINE_EXE)
        results: list[dict[str, str]] = []
        targets = self._load_standard_test_targets()
        per_general_steps = max(2, len(targets) + 1)
        total_steps = len(options) * per_general_steps
        self.begin_youtube_ws_session()
        try:
            self._set_runtime_override(True)
            if original_running:
                self._stop_component("zapret")
            for index, option in enumerate(options, start=1):
                if stop_callback is not None and stop_callback():
                    break
                self.settings.update(
                    selected_zapret_general=option["id"],
                    zapret_ipset_mode=str(option.get("ipset_mode", "loaded") or "loaded"),
                    zapret_game_filter_mode=str(option.get("game_mode", "tcpudp") or "tcpudp"),
                )
                base_step = (index - 1) * per_general_steps
                if progress_callback is not None:
                    progress_callback(base_step + 1, total_steps, option["name"])
                outcome = self._run_general_connectivity_check(
                    option["id"],
                    stop_callback=stop_callback,
                    targets=targets,
                    progress_callback=(
                        lambda completed, total, target_name, *, _base=base_step, _steps=per_general_steps, _option=option: (
                            progress_callback(
                                min(_base + 1 + completed, _base + _steps),
                                total_steps,
                                f"{_option['name']} - {target_name} ({completed}/{total})",
                            )
                            if progress_callback is not None
                            else None
                        )
                    ),
                )
                if progress_callback is not None:
                    progress_callback(base_step + per_general_steps, total_steps, option["name"])
                results.append(
                    {
                        "id": option["id"],
                        "name": option["name"],
                        "bundle": option["bundle"],
                        "status": str(outcome["status"]),
                        "error": str(outcome.get("error", "")),
                        "passed_targets": str(outcome.get("passed_targets", 0)),
                        "total_targets": str(outcome.get("total_targets", 0)),
                        "failed_targets": list(outcome.get("failed_targets", []) or []),
                        "skipped_targets": list(outcome.get("skipped_targets", []) or []),
                        "informational_targets": list(outcome.get("informational_targets", []) or []),
                        "youtube_ws_mode": outcome.get("youtube_ws_mode", self.current_youtube_ws_mode()),
                        "youtube_ws_active": outcome.get("youtube_ws_active", self.is_youtube_ws_active()),
                        "ipset_mode": str(option.get("ipset_mode", "loaded") or "loaded"),
                        "game_mode": str(option.get("game_mode", "tcpudp") or "tcpudp"),
                    }
                )
                self._stop_component("zapret")
        finally:
            self._set_runtime_override(False)
            self.end_youtube_ws_session()
            self.restore_diagnostic_settings(settings_snapshot)
            if original_running and str(settings_snapshot.get("selected_zapret_general", "")):
                self._start_component("zapret")
        return results

    def run_settings_diagnostics(
        self,
        progress_callback: Callable | None = None,
        stop_callback: Callable | None = None,
    ) -> dict[str, object]:
        original = self.settings.get()
        general_id = str(original.selected_zapret_general or "").strip()
        if not general_id:
            return {"results": [], "status": "error", "error": "No selected general"}
        ipset_modes = ["loaded", "none", "any"]
        game_modes = ["disabled", "tcpudp", "tcp", "udp"]
        combinations = [(ipset, game) for ipset in ipset_modes for game in game_modes]
        results: list[dict[str, object]] = []
        total = max(1, len(combinations))
        original_running = self._is_image_running(platform.ENGINE_EXE)
        settings_snapshot = self.capture_diagnostic_settings()
        targets = self._load_standard_test_targets()
        check_fn = self._run_batch_connectivity_check or self._run_connectivity_check
        self.begin_youtube_ws_session()
        try:
            if original_running:
                self._stop_component("zapret")
            for index, (ipset_mode, game_mode) in enumerate(combinations, start=1):
                if stop_callback is not None and stop_callback():
                    break
                self.settings.update(
                    selected_zapret_general=general_id,
                    zapret_ipset_mode=ipset_mode,
                    zapret_game_filter_mode=game_mode,
                )
                if progress_callback is not None:
                    progress_callback(index, total, f"{ipset_mode} / {game_mode}")
                outcome = check_fn(
                    general_id,
                    ipset_mode=ipset_mode,
                    game_mode=game_mode,
                    stop_callback=stop_callback,
                    targets=targets,
                )
                results.append({
                    "ipset_mode": ipset_mode,
                    "game_mode": game_mode,
                    "status": str(outcome.get("status", "error")),
                    "passed_targets": str(outcome.get("passed_targets", 0)),
                    "total_targets": str(outcome.get("total_targets", 0)),
                    "failed_targets": list(outcome.get("failed_targets", []) or []),
                    "skipped_targets": list(outcome.get("skipped_targets", []) or []),
                    "informational_targets": list(outcome.get("informational_targets", []) or []),
                    "youtube_ws_mode": outcome.get("youtube_ws_mode", self.current_youtube_ws_mode()),
                    "youtube_ws_active": outcome.get("youtube_ws_active", self.is_youtube_ws_active()),
                })
                self._stop_component("zapret")
        finally:
            self._stop_component("zapret")
            self.end_youtube_ws_session()
            self.restore_diagnostic_settings(settings_snapshot)
            if original_running and str(settings_snapshot.get("selected_zapret_general", "")):
                self._start_component("zapret")
            if self._reset_batch_state is not None:
                self._reset_batch_state()
        best = max(results, key=lambda r: int(r.get("passed_targets", 0))) if results else None
        report: dict[str, object] = {
            "results": results,
            "best": best,
            "status": "ok" if results else "error",
        }
        if self._routing_summary is not None:
            try:
                # Diagnostics never apply routes, but the report says what is
                # stored so a surprising autotune result can be explained.
                report["routing"] = self._routing_summary()
            except Exception:
                pass
        return self.apply_youtube_ws_metadata(report)

    def _run_general_connectivity_check(
        self,
        general_id: str,
        *,
        stop_callback: Callable | None = None,
        targets: list[dict[str, str]] | None = None,
        progress_callback: Callable | None = None,
    ) -> dict[str, object]:
        if targets is None:
            targets = self._load_standard_test_targets()
        if self._run_connectivity_check is None:
            return {"status": "error", "passed_targets": 0, "total_targets": len(targets), "failed_targets": [], "error": "connectivity check is unavailable"}
        return dict(self._run_connectivity_check(general_id, stop_callback=stop_callback, targets=targets, progress_callback=progress_callback))
