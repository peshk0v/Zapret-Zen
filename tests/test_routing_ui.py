"""Routing settings page: rows, labels, persistence and drag order.

Runs headless with ``QT_QPA_PLATFORM=offscreen``. The page is a mixin, so the
test binds it to a tiny fake context instead of building the whole MainWindow;
when Qt is not importable (for example a bare Python on the build host) the
module is skipped.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

QT_ERROR: Exception | None = None
_RoutingSettingsMixin = None
try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
except Exception as error:  # pragma: no cover - depends on the environment
    QT_ERROR = error
else:
    try:
        from zapret_zen.ui.main_window import _RoutingSettingsMixin
    except Exception as error:  # pragma: no cover - missing app dependencies
        QT_ERROR = error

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


class _Settings:
    def __init__(self, rules: list[dict]) -> None:
        self.data = SimpleNamespace(
            routing_rules=[dict(rule) for rule in rules],
            selected_zapret_general="base|general.bat",
        )
        self.updates: list[dict] = []

    def get(self) -> SimpleNamespace:
        return self.data

    def update(self, **changes: object) -> SimpleNamespace:
        self.updates.append(dict(changes))
        for key, value in changes.items():
            setattr(self.data, key, value)
        return self.data


class _Harness(_RoutingSettingsMixin):
    def __init__(self, rules: list[dict]) -> None:
        self.settings = _Settings(rules)
        self.context = SimpleNamespace(
            processes=SimpleNamespace(list_zapret_generals=lambda: list(OPTIONS)),
            settings=self.settings,
        )
        self._general_options_cache = [dict(option) for option in OPTIONS]
        self._routing_sections: dict[str, list[str]] = {}
        self._routing_loading = False

    def _t(self, key: str, en: str = "") -> str:
        return en or key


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


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class RoutingPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            # test_backend_worker_sidecar creates a QCoreApplication first, and
            # Qt allows only one application object per process.
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def _page(self, rules: list[dict]) -> "_Harness":
        harness = _Harness(rules)
        page, _ctrl = harness._build_routing_settings_page()
        harness.page = page
        return harness

    def test_saved_rules_are_rendered_with_bundle_labels(self) -> None:
        harness = self._page(
            [
                _rule("yt", ["googlevideo.com"], "netzapret|Universal V14.bat"),
                _rule("tls", ["example.com"], "base|general.bat", enabled=False),
            ]
        )
        table = harness._routing_table
        self.assertEqual(table.rowCount(), 2)
        self.assertEqual(table.item(0, 0).text(), "yt")
        self.assertEqual(table.item(0, 1).text(), "googlevideo.com")
        self.assertEqual(
            table.cellWidget(0, 2).currentText(), "(NetZapret) Universal V14.bat"
        )
        self.assertEqual(table.item(1, 0).checkState(), Qt.CheckState.Unchecked)

    def test_adding_a_rule_persists_a_mapping(self) -> None:
        harness = self._page([_rule("yt", ["googlevideo.com"], "base|general.bat")])
        harness._add_routing_rule()
        table = harness._routing_table
        self.assertEqual(table.rowCount(), 2)
        saved = harness.settings.data.routing_rules
        self.assertEqual([rule["id"] for rule in saved], ["yt", "route-1"])
        self.assertEqual(saved[-1]["strategy_id"], "base|general.bat")
        self.assertEqual(
            set(saved[-1]), {"id", "enabled", "hostlist", "strategy_id", "sections"}
        )

    def test_removing_the_selected_rule_persists(self) -> None:
        harness = self._page(
            [
                _rule("one", ["a.example"], "base|general.bat"),
                _rule("two", ["b.example"], "base|general.bat"),
            ]
        )
        harness._routing_table.selectRow(0)
        harness._remove_routing_rule()
        self.assertEqual(
            [rule["id"] for rule in harness.settings.data.routing_rules], ["two"]
        )

    def test_editing_domains_and_enabled_state_persists(self) -> None:
        harness = self._page([_rule("yt", ["googlevideo.com"], "base|general.bat")])
        table = harness._routing_table
        table.item(0, 1).setText("YouTube.com, googlevideo.com")
        table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        harness._save_routing_rules()
        saved = harness.settings.data.routing_rules[0]
        self.assertEqual(saved["hostlist"], ["youtube.com", "googlevideo.com"])
        self.assertFalse(saved["enabled"])

    def test_drag_reorder_changes_both_table_and_settings(self) -> None:
        harness = self._page(
            [
                _rule("a", ["a.example"], "base|general.bat"),
                _rule("b", ["b.example"], "base|general.bat"),
                _rule("c", ["c.example"], "base|general.bat"),
            ]
        )
        table = harness._routing_table
        harness._on_routing_rows_dropped([0], 3)
        self.assertEqual(
            [table.item(row, 0).text() for row in range(table.rowCount())],
            ["b", "c", "a"],
        )
        self.assertEqual(
            [rule["id"] for rule in harness.settings.data.routing_rules],
            ["b", "c", "a"],
        )

    def test_missing_strategy_is_kept_and_reported(self) -> None:
        harness = self._page([_rule("gone", ["x.example"], "removed|script.bat")])
        table = harness._routing_table
        self.assertEqual(table.cellWidget(0, 2).currentText(), "(missing) removed|script.bat")
        self.assertIn("Missing strategies", harness._routing_status.text())
        self.assertEqual(
            harness.settings.data.routing_rules[0]["strategy_id"], "removed|script.bat"
        )

    def test_sections_survive_an_edit_and_reset_with_the_strategy(self) -> None:
        harness = self._page(
            [_rule("yt", ["googlevideo.com"], "base|general.bat", sections=["tcp:443"])]
        )
        harness._save_routing_rules()
        self.assertEqual(harness.settings.data.routing_rules[0]["sections"], ["tcp:443"])

        table = harness._routing_table
        table.cellWidget(0, 2).setCurrentIndex(1)
        harness._save_routing_rules()
        self.assertEqual(harness.settings.data.routing_rules[0]["sections"], [])
        self.assertEqual(
            harness.settings.data.routing_rules[0]["strategy_id"],
            "netzapret|Universal V14.bat",
        )

    def test_empty_page_reports_no_rules(self) -> None:
        harness = self._page([])
        self.assertEqual(harness._routing_table.rowCount(), 0)
        self.assertEqual(harness._routing_status.text(), "No routing rules yet.")


if __name__ == "__main__":
    unittest.main()
