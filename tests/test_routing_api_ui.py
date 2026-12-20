"""UI integration tests for the routing API v1 client wiring."""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

QT_ERROR: Exception | None = None
_RoutingSettingsMixin = None
MainWindow = None
QApplication = None
QLabel = None
QPushButton = None
QProgressBar = None
Qt = None
try:
    from PySide6.QtCore import Qt as _Qt
    from PySide6.QtWidgets import QApplication as _QApplication
    from PySide6.QtWidgets import QLabel as _QLabel
    from PySide6.QtWidgets import QPushButton as _QPushButton
    from PySide6.QtWidgets import QProgressBar as _QProgressBar
except Exception as error:  # pragma: no cover - depends on environment
    QT_ERROR = error
else:
    try:
        from zapret_zen.ui.main_window import MainWindow as _MainWindow
        from zapret_zen.ui.main_window import _RoutingSettingsMixin as _Mixin
    except Exception as error:  # pragma: no cover - missing app deps
        QT_ERROR = error
    else:
        MainWindow = _MainWindow
        _RoutingSettingsMixin = _Mixin
        QApplication = _QApplication
        QLabel = _QLabel
        QPushButton = _QPushButton
        QProgressBar = _QProgressBar
        Qt = _Qt

from zapret_zen.services.routing_api import ApiError


OPTIONS = [
    {
        "id": "base|general.bat",
        "name": "general.bat",
        "bundle": "",
        "bundle_id": "base",
        "path": "/tmp/general.bat",
    },
    {
        "id": "netzapret|Universal V14.bat",
        "name": "Universal V14.bat",
        "bundle": "NetZapret",
        "bundle_id": "netzapret",
        "path": "/tmp/Universal V14.bat",
    },
]


def _route_rule(rule_id: str, hostlist: list[str], strategy: str, **overrides):
    rule = {
        "id": rule_id,
        "enabled": True,
        "hostlist": list(hostlist),
        "strategy": {"kind": "zapret", "strategy_id": strategy, "sections": []},
        "priority": 100,
        "pinned": False,
        "source": "user",
    }
    rule.update(overrides)
    return rule


def _config(rules: list[dict], *, revision: int = 5, base: str = "base|general.bat"):
    return {
        "schema_version": 1,
        "revision": revision,
        "global": {
            "strategy": {"kind": "zapret", "strategy_id": base, "sections": []},
            "manual": False,
            "exclude_hosts": [],
            "exclude_ips": [],
        },
        "rules": rules,
        "selected_service_ids": ["discord"],
        "settings": {},
    }


class _FakeApiClient:
    available = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.responses: dict[str, object] = {}
        self.revision = 5
        self._next = 0

    def supports(self, method: str | None = None) -> bool:
        return True

    def add_event_listener(self, callback) -> None:
        return None

    def _invoke(self, method: str, params: dict, callbacks: dict):
        self.calls.append((method, copy.deepcopy(params)))
        on_done = callbacks.get("on_done")
        on_error = callbacks.get("on_error")
        result = self.responses.get(method)
        if callable(result):
            result = result(params)
        if isinstance(result, ApiError):
            if on_error is not None:
                on_error(result)
            return f"call-{len(self.calls)}"
        if result is None:
            if method in {
                "routing.upsert_rule",
                "routing.remove_rule",
                "routing.set_rule_enabled",
                "routing.reorder_rules",
                "routing.replace_rules",
                "routing.autoselect.apply",
                "routing.import_apply",
                "catalog.import_apply",
            }:
                self.revision += 1
                result = {"state": {"revision": self.revision}, "history_entry_id": 1}
            else:
                result = {}
        if on_done is not None:
            on_done(copy.deepcopy(result))
        return f"call-{len(self.calls)}"

    def api_info(self, **kw):
        return self._invoke("api.info", {}, kw)

    def get_config(self, **kw):
        return self._invoke("routing.get_config", {}, kw)

    def get_state(self, **kw):
        return self._invoke("routing.get_state", {}, kw)

    def list_services(self, **kw):
        return self._invoke("services.list", {}, kw)

    def list_strategies(self, **kw):
        return self._invoke("strategies.list", {}, kw)

    def list_routes(self, **kw):
        return self._invoke("routes.list", {}, kw)

    def history(self, *, limit=None, before_id=None, **kw):
        params = {}
        if limit is not None:
            params["limit"] = int(limit)
        if before_id is not None:
            params["before_id"] = int(before_id)
        return self._invoke("routing.history", params, kw)

    def upsert_rule(self, rule, *, expected_revision=None, **kw):
        params = {"rule": rule}
        if expected_revision is not None:
            params["expected_revision"] = expected_revision
        return self._invoke("routing.upsert_rule", params, kw)

    def remove_rule(self, rule_id, *, expected_revision=None, **kw):
        params = {"rule_id": rule_id}
        if expected_revision is not None:
            params["expected_revision"] = expected_revision
        return self._invoke("routing.remove_rule", params, kw)

    def set_rule_enabled(self, rule_id, enabled, *, expected_revision=None, **kw):
        params = {"rule_id": rule_id, "enabled": enabled}
        if expected_revision is not None:
            params["expected_revision"] = expected_revision
        return self._invoke("routing.set_rule_enabled", params, kw)

    def reorder_rules(self, ordered_rule_ids, *, expected_revision=None, **kw):
        params = {"ordered_rule_ids": list(ordered_rule_ids)}
        if expected_revision is not None:
            params["expected_revision"] = expected_revision
        return self._invoke("routing.reorder_rules", params, kw)

    def replace_rules(self, rules, *, overwrite_user_rules=False, expected_revision=None, **kw):
        params = {"rules": list(rules), "overwrite_user_rules": overwrite_user_rules}
        if expected_revision is not None:
            params["expected_revision"] = expected_revision
        return self._invoke("routing.replace_rules", params, kw)

    def set_global(self, strategy, manual, *, expected_revision=None, **kw):
        params = {"strategy": strategy, "manual": manual}
        if expected_revision is not None:
            params["expected_revision"] = expected_revision
        return self._invoke("routing.set_global", params, kw)

    def check_start(self, params=None, **kw):
        return self._invoke("check.start", params or {}, kw)

    def autoselect_start(self, params=None, **kw):
        return self._invoke("autoselect.start", params or {}, kw)

    def autoselect_apply(self, params, **kw):
        return self._invoke("autoselect.apply", params, kw)

    def operation_get(self, operation_id, **kw):
        return self._invoke("operation.get", {"operation_id": operation_id}, kw)

    def operation_cancel(self, operation_id, **kw):
        return self._invoke("operation.cancel", {"operation_id": operation_id}, kw)

    def export_config(self, **kw):
        return self._invoke("routing.export_config", {}, kw)

    def import_preview(self, document, **kw):
        return self._invoke("routing.import_preview", {"document": document}, kw)

    def import_apply(self, document, *, expected_revision, overwrite_user_rules=False, **kw):
        return self._invoke(
            "routing.import_apply",
            {
                "document": document,
                "expected_revision": expected_revision,
                "overwrite_user_rules": overwrite_user_rules,
            },
            kw,
        )

    def catalog_export(self, **kw):
        return self._invoke("catalog.export", {}, kw)

    def catalog_import_preview(self, document, **kw):
        return self._invoke("catalog.import_preview", {"document": document}, kw)

    def catalog_import_apply(self, document, **kw):
        return self._invoke("catalog.import_apply", {"document": document}, kw)


class _Settings:
    def __init__(self, rules: list[dict] | None = None) -> None:
        self.values = {
            "routing_rules": [dict(rule) for rule in (rules or [])],
            "selected_zapret_general": "base|general.bat",
            "selected_service_ids": [],
            "zapret_ipset_mode": "loaded",
            "zapret_game_filter_mode": "tcpudp",
            "favorite_zapret_generals": [],
        }
        self.updates: list[dict] = []

    def get(self) -> SimpleNamespace:
        return SimpleNamespace(**self.values)

    def update(self, **changes: object) -> SimpleNamespace:
        self.updates.append(dict(changes))
        self.values.update(changes)
        return self.get()


class _RoutingHarness(_RoutingSettingsMixin):
    def __init__(self, rules: list[dict] | None = None) -> None:
        self.settings = _Settings(rules)
        self.context = SimpleNamespace(
            settings=self.settings,
            processes=SimpleNamespace(list_zapret_generals=lambda: list(OPTIONS)),
            logging=SimpleNamespace(log=lambda *args, **kwargs: None),
        )
        self._general_options_cache = [dict(option) for option in OPTIONS]
        self._routing_sections: dict[str, list[str]] = {}
        self._routing_loading = False
        self._routing_api = None
        self.events: list[dict] = []
        self.dirty: list[tuple] = []
        self.refreshed = 0
        self.routing_refreshed = 0

    def _t(self, key: str, en: str = "") -> str:
        return en or key

    def _mark_dirty(self, *sections: str) -> None:
        self.dirty.append(sections)

    def refresh_all(self) -> None:
        self.refreshed += 1

    def _flush_routing_save(self) -> None:
        return None


class _SmartHarness(_RoutingHarness):
    def __init__(self) -> None:
        super().__init__(
            [
                {
                    "id": "manual",
                    "enabled": True,
                    "hostlist": ["x.example"],
                    "strategy_id": "old|general.bat",
                    "sections": [],
                }
            ]
        )
        self._smart_autoselect_task_id = None
        self._smart_autoselect_operation_id = None
        self._smart_autoselect_cancelled = False
        self._smart_autoselect_pending_proposal = None
        self._smart_autoselect_use_api = False
        self._smart_autoselect_status = QLabel("")
        self._smart_autoselect_result = QLabel("")
        self._smart_autoselect_progress = QProgressBar()
        self._smart_autoselect_start = QPushButton("start")
        self._routing_table = object()

    def _refresh_routing_page(self) -> None:
        self.routing_refreshed += 1

    def _on_smart_autoselect_progress(self, payload: dict) -> None:
        return MainWindow._on_smart_autoselect_progress(self, payload)

    def _cancel_active_smart_autoselect(self) -> None:
        return MainWindow._cancel_active_smart_autoselect(self)


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class RoutingApiUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def _page(self, harness: _RoutingHarness):
        page, _ = harness._build_routing_settings_page()
        harness.page = page
        return harness

    def test_refresh_reads_config_strategies_and_history_from_api(self) -> None:
        harness = _RoutingHarness([])
        client = _FakeApiClient()
        harness._routing_api = client
        config = _config(
            [
                _route_rule("yt", ["youtube.com"], "netzapret|Universal V14.bat", pinned=True),
                _route_rule("x", ["x.com"], "base|general.bat", enabled=False),
            ]
        )
        client.responses["routing.get_config"] = config
        client.responses["strategies.list"] = [
            {"id": "base|general.bat", "name": "general.bat", "bundle": "", "sections": [], "available": True},
            {"id": "netzapret|Universal V14.bat", "name": "Universal V14.bat", "bundle": "NetZapret", "sections": [], "available": True},
        ]
        client.responses["routing.history"] = {"entries": [], "next_before_id": None, "retention": {"max_age_days": 30, "max_entries": 1000}}
        self._page(harness)

        methods = [method for method, _ in client.calls]
        self.assertIn("routing.get_config", methods)
        self.assertIn("strategies.list", methods)
        self.assertIn("routing.history", methods)
        table = harness._routing_table
        self.assertEqual(table.rowCount(), 2)
        self.assertEqual(table.item(0, 1).text(), "youtube.com")
        self.assertEqual(
            table.cellWidget(0, 2).currentText(), "(NetZapret) Universal V14.bat"
        )
        self.assertEqual(table.item(1, 0).checkState(), Qt.CheckState.Unchecked)
        meta = table.item(0, 0).data(Qt.ItemDataRole.UserRole)
        self.assertTrue(meta["pinned"])
        self.assertEqual(meta["source"], "user")
        self.assertEqual(harness._routing_api_revision, 5)
        self.assertEqual(harness.settings.values["routing_rules"][0]["id"], "yt")
        self.assertEqual(harness.settings.values["selected_zapret_general"], "base|general.bat")
        self.assertEqual(harness.settings.values["selected_service_ids"], ["discord"])
        self.assertEqual(harness._routing_api_strategies[0]["id"], "base|general.bat")
        self.assertEqual(harness._routing_history_page["entries"], [])

    def test_manual_edits_use_api_mutations_and_preserve_pinned_rule_metadata(self) -> None:
        harness = _RoutingHarness([])
        client = _FakeApiClient()
        harness._routing_api = client
        client.responses["routing.get_config"] = _config(
            [
                _route_rule("a", ["a.example"], "base|general.bat", pinned=True, priority=42),
                _route_rule("b", ["b.example"], "base|general.bat"),
            ],
            revision=5,
        )
        self._page(harness)
        table = harness._routing_table

        table.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
        harness._save_routing_rules()
        enable_calls = [item for item in client.calls if item[0] == "routing.set_rule_enabled"]
        self.assertEqual(enable_calls[-1][1]["rule_id"], "b")
        self.assertFalse(enable_calls[-1][1]["enabled"])
        self.assertEqual(enable_calls[-1][1]["expected_revision"], 5)

        table.item(0, 1).setText("a.example, c.example")
        harness._save_routing_rules()
        upsert_calls = [item for item in client.calls if item[0] == "routing.upsert_rule"]
        self.assertEqual(upsert_calls[-1][1]["rule"]["id"], "a")
        self.assertTrue(upsert_calls[-1][1]["rule"]["pinned"])
        self.assertEqual(upsert_calls[-1][1]["rule"]["priority"], 42)
        self.assertEqual(upsert_calls[-1][1]["rule"]["hostlist"], ["a.example", "c.example"])
        self.assertEqual(upsert_calls[-1][1]["expected_revision"], 6)

        harness._on_routing_rows_dropped([1], 0)
        reorder_calls = [item for item in client.calls if item[0] == "routing.reorder_rules"]
        self.assertEqual(reorder_calls[-1][1]["ordered_rule_ids"], ["b", "a"])

        table.selectRow(0)
        harness._remove_routing_rule()
        remove_calls = [item for item in client.calls if item[0] == "routing.remove_rule"]
        self.assertEqual(remove_calls[-1][1]["rule_id"], "b")

    def test_snapshot_loading_caches_state_services_strategies_and_history(self) -> None:
        harness = _RoutingHarness([])
        client = _FakeApiClient()
        harness._routing_api = client
        config = _config([_route_rule("a", ["a.example"], "base|general.bat")], revision=9)
        client.responses["api.info"] = {"api_version": 1, "core_version": "0.1.0"}
        client.responses["routing.get_state"] = {"revision": 9, "config": config, "issues": []}
        client.responses["services.list"] = [{"id": "discord", "name": "Discord", "selected": True, "parts": []}]
        client.responses["strategies.list"] = [{"id": "base|general.bat", "name": "general.bat", "bundle": "", "sections": []}]
        client.responses["routing.history"] = {"entries": [], "next_before_id": None}
        self._page(harness)
        client.calls.clear()
        harness._load_routing_api_snapshot()
        methods = {method for method, _ in client.calls}
        self.assertTrue(
            {"api.info", "routing.get_state", "services.list", "strategies.list", "routing.history"}
            <= methods
        )
        self.assertEqual(harness._routing_api_info["core_version"], "0.1.0")
        self.assertEqual(harness._routing_api_state["revision"], 9)
        self.assertEqual(harness._routing_api_services[0]["id"], "discord")
        self.assertEqual(harness._routing_history_page["entries"], [])
        self.assertEqual(harness._routing_api_revision, 9)

    def test_smart_autoselect_uses_operations_proposal_and_confirm_apply(self) -> None:
        harness = _SmartHarness()
        client = _FakeApiClient()
        harness._routing_api = client
        client.responses["autoselect.start"] = {
            "operation_id": "op-7",
            "kind": "autoselect",
            "state": "running",
        }
        proposal = {
            "base_strategy_id": "base|general.bat",
            "base_strategy_changed": True,
            "proposed_rules": [
                {
                    "id": "smart-1",
                    "enabled": True,
                    "hostlist": ["a.example"],
                    "strategy": {"kind": "zapret", "strategy_id": "netzapret|Universal V14.bat", "sections": []},
                    "priority": 100,
                    "pinned": False,
                    "source": "smart",
                }
            ],
            "preserved_rules": [],
            "diff": {
                "added": [
                    {
                        "id": "smart-1",
                        "enabled": True,
                        "hostlist": ["a.example"],
                        "strategy": {"kind": "zapret", "strategy_id": "netzapret|Universal V14.bat", "sections": []},
                        "priority": 100,
                        "pinned": False,
                        "source": "smart",
                    }
                ],
                "changed": [],
                "removed": [],
                "global_changed": True,
                "warnings": [],
            },
            "uncovered": [
                {"service_id": "", "part_id": None, "domains": ["slow.example"], "reason": "none", "suggestion": "retry_check"}
            ],
            "reasons": ["base strategy change", "awaiting_stable_observations (1/2)"],
            "ready": False,
            "degraded": False,
            "candidate_observations": 1,
            "required_stable_observations": 2,
            "signature": "sig",
        }
        result = {
            "status": "ok",
            "cancelled": False,
            "base_strategy_id": "base|general.bat",
            "base_name": "general.bat",
            "base_bundle": "",
            "rules": [],
            "uncovered": ["slow.example"],
            "domains": ["a.example", "slow.example"],
            "covered_count": 1,
            "domains_count": 2,
            "reasons": proposal["reasons"],
            "proposal": proposal,
        }
        harness._smart_autoselect_rows = []
        before = dict(harness.settings.values)

        MainWindow._start_smart_autoselect(harness)
        start_calls = [item for item in client.calls if item[0] == "autoselect.start"]
        self.assertEqual(len(start_calls), 1)
        self.assertEqual(start_calls[0][1]["ipset_mode"], "loaded")
        self.assertEqual(start_calls[0][1]["game_filter_mode"], "tcpudp")
        self.assertEqual(harness._smart_autoselect_operation_id, "op-7")

        harness._on_routing_api_event(
            {
                "event": "operation.progress",
                "operation_id": "op-7",
                "data": {
                    "op": "autoselect",
                    "data": {
                        "stage": "scan",
                        "strategy_index": 1,
                        "strategy_total": 2,
                        "strategy_id": "base|general.bat",
                        "strategy_name": "general.bat",
                    },
                },
            }
        )
        self.assertEqual(harness._smart_autoselect_progress.maximum(), 2)
        self.assertEqual(harness._smart_autoselect_progress.value(), 1)
        self.assertIn("general.bat", harness._smart_autoselect_status.text())

        harness._on_routing_api_event(
            {
                "event": "operation.completed",
                "operation_id": "op-7",
                "data": {"op": "autoselect", "data": result},
            }
        )
        self.assertEqual(harness.settings.values, before)
        pending = harness._smart_autoselect_pending_proposal
        self.assertIsInstance(pending, dict)
        self.assertEqual(pending["operation_id"], "op-7")
        self.assertIn("+1", harness._smart_autoselect_result.text())
        self.assertIn("slow.example", harness._smart_autoselect_result.text())
        self.assertIn("unchanged", harness._smart_autoselect_result.text().lower())
        self.assertEqual(harness._smart_autoselect_start.text(), "Apply proposal")
        self.assertTrue(harness._smart_autoselect_start.isEnabled())
        self.assertEqual(
            [item for item in client.calls if item[0] == "routing.upsert_rule"], []
        )

        applied_config = _config(
            [
                _route_rule("manual", ["x.example"], "old|general.bat"),
                _route_rule(
                    "smart-1",
                    ["a.example"],
                    "netzapret|Universal V14.bat",
                    source="smart",
                ),
            ],
            revision=10,
            base="base|general.bat",
        )
        client.responses["autoselect.apply"] = {
            "state": {"revision": 10, "config": applied_config},
            "runtime_rebuilt": True,
            "restart_required": False,
            "history_entry_id": 7,
        }
        MainWindow._start_smart_autoselect(harness)
        apply_calls = [item for item in client.calls if item[0] == "autoselect.apply"]
        self.assertEqual(len(apply_calls), 1)
        self.assertEqual(apply_calls[0][1]["operation_id"], "op-7")
        self.assertTrue(apply_calls[0][1]["apply_base_strategy"])
        self.assertTrue(apply_calls[0][1]["restart_engine"])
        self.assertFalse(apply_calls[0][1]["overwrite_user_rules"])
        rules = harness.settings.values["routing_rules"]
        self.assertEqual([rule["id"] for rule in rules], ["manual", "smart-1"])
        self.assertIsNone(harness._smart_autoselect_pending_proposal)
        self.assertEqual(harness._smart_autoselect_start.text(), "Start scan")

    def test_smart_autoselect_cancel_calls_operation_cancel_and_keeps_settings(self) -> None:
        harness = _SmartHarness()
        client = _FakeApiClient()
        harness._routing_api = client
        harness._smart_autoselect_operation_id = "op-9"
        harness._smart_autoselect_task_id = "task-1"
        before = dict(harness.settings.values)
        MainWindow._cancel_smart_autoselect(harness)
        cancel_calls = [item for item in client.calls if item[0] == "operation.cancel"]
        self.assertEqual(cancel_calls[-1][1]["operation_id"], "op-9")
        self.assertTrue(harness._smart_autoselect_cancelled)
        harness._on_routing_api_event(
            {"event": "operation.cancelled", "operation_id": "op-9", "data": {}}
        )
        self.assertEqual(harness.settings.values, before)
        self.assertIsNone(harness._smart_autoselect_pending_proposal)
        self.assertTrue(harness._smart_autoselect_status.text())

    def test_check_operation_progress_completion_and_cancel_use_api(self) -> None:
        harness = _RoutingHarness([])
        client = _FakeApiClient()
        harness._routing_api = client
        client.responses["check.start"] = {"operation_id": "chk-1", "kind": "connectivity_check", "state": "running"}
        progress: list[dict] = []
        done: list[dict] = []
        cancelled: list[dict] = []
        task_id = harness.start_routing_check_via_api(
            {"strategy_id": "base|general.bat", "targets": []},
            on_progress=progress.append,
            on_done=done.append,
            on_cancelled=cancelled.append,
        )
        self.assertEqual(task_id, "call-1")
        self.assertEqual(harness._routing_check_operation_id, "chk-1")
        self.assertEqual(
            [item[1] for item in client.calls if item[0] == "check.start"][-1]["strategy_id"],
            "base|general.bat",
        )
        harness._on_routing_api_event(
            {
                "event": "operation.progress",
                "operation_id": "chk-1",
                "data": {
                    "op": "check",
                    "data": {
                        "current": 1,
                        "total": 2,
                        "target": "a.example",
                        "strategy_id": "base|general.bat",
                        "status": None,
                    },
                },
            }
        )
        self.assertEqual(progress[-1]["target"], "a.example")
        check_result = {
            "status": "ok",
            "strategy_id": "base|general.bat",
            "passed_targets": 2,
            "total_targets": 2,
            "failed_targets": [],
            "blocked_targets": [],
            "skipped_targets": [],
            "issues": [],
        }
        harness._on_routing_api_event(
            {
                "event": "operation.completed",
                "operation_id": "chk-1",
                "data": {"op": "check", "data": check_result},
            }
        )
        self.assertEqual(done[-1]["status"], "ok")
        self.assertIsNone(harness._routing_check_operation_id)

        client.responses["check.start"] = {"operation_id": "chk-2", "kind": "connectivity_check", "state": "running"}
        harness.start_routing_check_via_api({"strategy_id": "base|general.bat"}, on_cancelled=cancelled.append)
        harness.cancel_routing_check_via_api()
        cancel_calls = [item for item in client.calls if item[0] == "operation.cancel"]
        self.assertEqual(cancel_calls[-1][1]["operation_id"], "chk-2")
        harness._on_routing_api_event(
            {"event": "operation.cancelled", "operation_id": "chk-2", "data": {"op": "check", "data": {}}}
        )
        self.assertTrue(cancelled)

    def test_import_export_ui_methods_use_api_preview_and_confirm(self) -> None:
        harness = _RoutingHarness([])
        client = _FakeApiClient()
        harness._routing_api = client
        document = {"schema_version": 1, "exported_at": "", "config": _config([]), "settings": {}}
        preview = {
            "valid": True,
            "errors": [],
            "warnings": [],
            "diff": {"added": [{"id": "a"}], "changed": [], "removed": [], "global_changed": False},
            "base_revision": 5,
        }
        client.responses["routing.export_config"] = document
        client.responses["routing.import_preview"] = preview
        client.responses["catalog.export"] = {"schema_version": 1, "services": []}
        client.responses["catalog.import_preview"] = {
            "valid": True,
            "errors": [],
            "warnings": [],
            "diff": {"added": ["x"], "changed": [], "removed": []},
            "checksum_sha256": "0" * 64,
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            export_path = root / "routing-export.json"
            exported: list[str] = []
            harness.export_routing_config_to_file(export_path, on_done=exported.append)
            self.assertEqual(exported, [str(export_path)])
            self.assertEqual(json.loads(export_path.read_text(encoding="utf-8")), document)

            import_path = root / "routing-import.json"
            import_path.write_text(json.dumps(document), encoding="utf-8")
            seen: list[dict] = []
            harness.preview_routing_import_from_file(import_path, on_preview=seen.append)
            self.assertEqual(seen[0], preview)
            self.assertFalse(any(method == "routing.import_apply" for method, _ in client.calls))

            applied: list[dict] = []
            client.responses["routing.import_apply"] = {
                "state": {"revision": 6, "config": _config([], revision=6)},
                "history_entry_id": 1,
            }
            harness.apply_routing_import(
                document, 5, overwrite_user_rules=True, on_done=applied.append
            )
            apply_call = [item for item in client.calls if item[0] == "routing.import_apply"][-1]
            self.assertEqual(apply_call[1]["expected_revision"], 5)
            self.assertTrue(apply_call[1]["overwrite_user_rules"])
            self.assertTrue(applied)

            catalog_path = root / "catalog.json"
            harness.export_service_catalog_to_file(catalog_path)
            self.assertEqual(json.loads(catalog_path.read_text(encoding="utf-8"))["schema_version"], 1)
            catalog_seen: list[dict] = []
            harness.preview_catalog_import_from_file(catalog_path, on_preview=catalog_seen.append)
            self.assertEqual(catalog_seen[0]["diff"]["added"], ["x"])
            self.assertFalse(any(method == "catalog.import_apply" for method, _ in client.calls))
            harness.apply_catalog_import({"services": []})
            self.assertTrue(any(method == "catalog.import_apply" for method, _ in client.calls))


if __name__ == "__main__":
    unittest.main()
