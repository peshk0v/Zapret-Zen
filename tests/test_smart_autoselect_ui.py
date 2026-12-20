"""Applying a smart auto-select result in the UI process.

The backend only scans and restores its diagnostic snapshot; the window writes
the chosen strategy and routing rules into settings. These tests bind the real
window method to a fake context, so they run headless.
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
MainWindow = None
try:
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton
except Exception as error:  # pragma: no cover - depends on the environment
    QT_ERROR = error
else:
    try:
        from zapret_zen.ui.main_window import MainWindow
    except Exception as error:  # pragma: no cover - missing app dependencies
        QT_ERROR = error


class _Settings:
    def __init__(self, events: list | None = None) -> None:
        self.events = events
        self.values = {
            "selected_zapret_general": "old|general.bat",
            "zapret_ipset_mode": "loaded",
            "zapret_game_filter_mode": "tcpudp",
            "routing_rules": [{"id": "manual", "enabled": True, "hostlist": ["x.example"],
                               "strategy_id": "old|general.bat", "sections": []}],
            "favorite_zapret_generals": [],
        }
        self.updates: list[dict] = []

    def get(self) -> SimpleNamespace:
        return SimpleNamespace(**self.values)

    def update(self, **changes: object) -> SimpleNamespace:
        self.updates.append(dict(changes))
        if self.events is not None:
            self.events.append(("update", dict(changes)))
        self.values.update(changes)
        return self.get()


class _Harness:
    def __init__(self) -> None:
        self.events: list = []
        self.settings = _Settings(self.events)
        self.context = SimpleNamespace(settings=self.settings)
        self._smart_autoselect_task_id = "task-1"
        self._smart_autoselect_cancelled = False
        self._smart_autoselect_status = QLabel("")
        self._smart_autoselect_result = QLabel("")
        self._smart_autoselect_progress = None
        self._smart_autoselect_start = QPushButton("start")
        self._routing_table = object()
        self.refreshed = 0
        self.routing_refreshed = 0
        self.dirty: list[tuple] = []

    def _t(self, ru: str, en: str | None = None) -> str:
        return en if en is not None else ru

    def _mark_dirty(self, *sections: str) -> None:
        self.dirty.append(sections)

    def refresh_all(self) -> None:
        self.refreshed += 1

    def _refresh_routing_page(self) -> None:
        self.routing_refreshed += 1

    def _flush_routing_save(self) -> None:
        self.events.append(("flush", None))

    def done(self, payload: dict) -> None:
        MainWindow._on_smart_autoselect_done(self, payload)

    def progress(self, payload: dict) -> None:
        MainWindow._on_smart_autoselect_progress(self, payload)


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class SmartAutoselectApplyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_success_writes_base_strategy_and_rules(self) -> None:
        harness = _Harness()
        harness.done(
            {
                "status": "ok",
                "base_strategy_id": "base|general.bat",
                "base_name": "general.bat",
                "base_bundle": "",
                "ipset_mode": "any",
                "game_mode": "disabled",
                "rules": [
                    {
                        "id": "smart-1",
                        "enabled": True,
                        "hostlist": ["a.example"],
                        "strategy_id": "extra|v14.bat",
                        "sections": [],
                    }
                ],
                "uncovered": [],
                "covered_count": 3,
                "domains_count": 3,
            }
        )
        self.assertEqual(harness.settings.values["selected_zapret_general"], "base|general.bat")
        self.assertEqual(harness.settings.values["zapret_ipset_mode"], "any")
        self.assertEqual(harness.settings.values["zapret_game_filter_mode"], "disabled")
        rules = harness.settings.values["routing_rules"]
        self.assertEqual([rule["id"] for rule in rules], ["manual", "smart-1"])
        self.assertEqual(rules[0]["hostlist"], ["x.example"])
        self.assertEqual(rules[1]["hostlist"], ["a.example"])
        self.assertTrue(harness.settings.values["general_autotest_done"])
        self.assertEqual(harness.refreshed, 1)
        self.assertEqual(harness.routing_refreshed, 1)
        # A pending routing edit must be flushed before the new rules are saved,
        # otherwise the debounced save would overwrite them with the old table.
        flush_index = next(i for i, event in enumerate(harness.events) if event[0] == "flush")
        update_index = next(i for i, event in enumerate(harness.events) if event[0] == "update")
        self.assertLess(flush_index, update_index)
        self.assertIn("general.bat", harness._smart_autoselect_result.text())
        self.assertIn("3", harness._smart_autoselect_result.text())
        self.assertIsNone(harness._smart_autoselect_task_id)

    def test_cancel_and_no_working_strategy_leave_settings_alone(self) -> None:
        for payload in (
            {"status": "cancelled", "rules": [], "uncovered": ["a.example"]},
            {"status": "no_working_strategy", "rules": [], "uncovered": ["a.example"]},
        ):
            with self.subTest(status=payload["status"]):
                harness = _Harness()
                before = dict(harness.settings.values)
                harness.done(payload)
                self.assertEqual(harness.settings.values, before)
                self.assertEqual(harness.refreshed, 0)
                self.assertEqual(harness.routing_refreshed, 0)
                self.assertTrue(harness._smart_autoselect_status.text())

    def test_error_payload_is_shown_without_settings_updates(self) -> None:
        harness = _Harness()
        before = dict(harness.settings.values)
        harness.done({"status": "error", "error": "No routable domains in the test targets"})
        self.assertEqual(harness.settings.values, before)
        self.assertIn("No routable domains", harness._smart_autoselect_status.text())

    def test_manual_rules_are_preserved_and_win_conflict(self) -> None:
        harness = _Harness()
        harness.settings.values["routing_rules"] = [
            {
                "id": "manual",
                "enabled": True,
                "hostlist": ["a.example"],
                "strategy_id": "user|general.bat",
                "sections": [],
            },
            {
                "id": "smart-1",
                "enabled": True,
                "hostlist": ["old.example"],
                "strategy_id": "old|route.bat",
                "sections": [],
            },
        ]
        harness.done(
            {
                "status": "ok",
                "base_strategy_id": "base|general.bat",
                "base_name": "general.bat",
                "base_bundle": "",
                "ipset_mode": "loaded",
                "game_mode": "tcpudp",
                "rules": [
                    {
                        "id": "smart-1",
                        "enabled": True,
                        "hostlist": ["a.example", "b.example"],
                        "strategy_id": "extra|v14.bat",
                        "sections": [],
                    }
                ],
                "uncovered": [],
                "covered_count": 2,
                "domains_count": 2,
            }
        )
        rules = harness.settings.values["routing_rules"]
        self.assertEqual([rule["id"] for rule in rules], ["manual", "smart-1"])
        self.assertEqual(rules[0]["hostlist"], ["a.example"])
        self.assertEqual(rules[1]["hostlist"], ["b.example"])
        self.assertNotIn("old.example", [host for rule in rules for host in rule["hostlist"]])

    def test_progress_updates_the_bar_and_status(self) -> None:
        from PySide6.QtWidgets import QProgressBar

        harness = _Harness()
        harness._smart_autoselect_progress = QProgressBar()
        harness.progress({"kind": "progress", "current": 2, "total": 5, "name": "b.bat"})
        self.assertEqual(harness._smart_autoselect_progress.maximum(), 5)
        self.assertEqual(harness._smart_autoselect_progress.value(), 2)
        self.assertIn("2", harness._smart_autoselect_status.text())
        harness.progress(
            {"kind": "scan_result", "result": {"name": "a.bat", "covered_count": 2}}
        )
        self.assertIn("a.bat", harness._smart_autoselect_status.text())


if __name__ == "__main__":
    unittest.main()
