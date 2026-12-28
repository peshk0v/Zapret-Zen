"""Dashboard component status logic and terminal-inspired row widget tests."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

QT_ERROR: Exception | None = None
MainWindow = None
try:
    from PySide6.QtWidgets import QApplication
except Exception as error:  # pragma: no cover
    QT_ERROR = error
else:
    try:
        from zapret_zen.domain.models import ComponentDefinition, ComponentState
        from zapret_zen.ui import main_window as _main_window
        from zapret_zen.ui.main_window import MainWindow as _MainWindow
        MainWindow = _MainWindow
    except Exception as error:  # pragma: no cover
        QT_ERROR = error


class _Harness:
    _component_defs = MainWindow._component_defs if MainWindow else None
    _component_states = MainWindow._component_states if MainWindow else None
    _master_active_components = MainWindow._master_active_components if MainWindow else None
    _component_display_name = MainWindow._component_display_name if MainWindow else None
    _dashboard_status_items = MainWindow._dashboard_status_items if MainWindow else None

    def __init__(self, defs: dict, states: dict, *, startup_ready: bool = True) -> None:
        self._component_defs_cache = dict(defs)
        self._component_states_cache = dict(states)
        self._startup_snapshot_ready = bool(startup_ready)
        self._autostart_in_progress = False
        self._toggle_in_progress = False
        self._loading_action = "connect"
        self._strategy_selection_active = False
        self._component_loading_buttons = {}

    def _t(self, ru: str, en: str = "") -> str:
        return en or ru


def _def(component_id: str, name: str, enabled: bool = True) -> ComponentDefinition:
    return ComponentDefinition(
        id=component_id,
        name=name,
        description="",
        version="1",
        source="",
        command=[],
        enabled=enabled,
        autostart=False,
    )


@unittest.skipIf(MainWindow is None, f"UI import failed: {QT_ERROR}")
class DashboardStatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_status_reflects_real_component_states(self) -> None:
        defs = {
            "zapret": _def("zapret", "Zapret"),
            "tg-ws-proxy": _def("tg-ws-proxy", "TG Proxy"),
            "dns-manager": _def("dns-manager", "DNS Manager", enabled=False),
        }
        states = {
            "zapret": ComponentState(component_id="zapret", status="running"),
            "tg-ws-proxy": ComponentState(component_id="tg-ws-proxy", status="stopped"),
            "dns-manager": ComponentState(component_id="dns-manager", status="stopped"),
        }
        harness = _Harness(defs, states)
        items = {item["id"]: item for item in harness._dashboard_status_items()}
        self.assertEqual(items["zapret"]["status"], "active")
        self.assertEqual(items["zapret"]["state"], "ACTIVE")
        # Disabled services are intentionally hidden from the status list.
        self.assertNotIn("tg-ws-proxy", items)
        self.assertNotIn("dns-manager", items)

    def test_error_state_and_loading_state_are_not_reported_as_active(self) -> None:
        defs = {"zapret": _def("zapret", "Zapret"), "tg-ws-proxy": _def("tg-ws-proxy", "TG Proxy")}
        states = {
            "zapret": ComponentState(component_id="zapret", status="error", last_error="failed"),
            "tg-ws-proxy": ComponentState(component_id="tg-ws-proxy", status="stopped"),
        }
        harness = _Harness(defs, states)
        items = {item["id"]: item for item in harness._dashboard_status_items()}
        self.assertEqual(items["zapret"]["status"], "error")
        self.assertEqual(items["zapret"]["state"], "ERROR")
        self.assertNotIn("tg-ws-proxy", items)

        harness._toggle_in_progress = True
        harness._loading_action = "connect"
        items = {item["id"]: item for item in harness._dashboard_status_items()}
        self.assertEqual(items["zapret"]["status"], "loading")
        self.assertEqual(items["zapret"]["state"], "STARTING...")
        harness._loading_action = "disconnect"
        items = {item["id"]: item for item in harness._dashboard_status_items()}
        self.assertEqual(items["zapret"]["state"], "STOPPING...")

    def test_startup_without_snapshot_is_loading_not_active(self) -> None:
        harness = _Harness({}, {}, startup_ready=False)
        items = harness._dashboard_status_items(startup_loading=True)
        self.assertTrue(items)
        self.assertTrue(all(item["status"] == "loading" for item in items))

    def test_status_row_widget_uses_accent_spinner_and_symbols(self) -> None:
        from zapret_zen.ui.design_system import resolve_tokens
        from zapret_zen.ui.main_window import DashboardStatusList

        tokens = resolve_tokens("dark", "#bfc3c9")
        widget = DashboardStatusList()
        widget.set_theme_tokens(tokens)
        widget.set_items(
            [
                {"id": "zapret", "name": "Zapret", "status": "active", "state": "ACTIVE"},
                {"id": "discord", "name": "Discord", "status": "loading", "state": "LOADING..."},
                {"id": "youtube", "name": "YouTube", "status": "disabled", "state": "DISABLED"},
                {"id": "tg-ws-proxy", "name": "TG Proxy", "status": "error", "state": "ERROR"},
            ]
        )
        self.assertEqual(set(widget.rows), {"zapret", "discord", "youtube", "tg-ws-proxy"})
        active = widget.rows["zapret"]
        self.assertEqual(active.status, "active")
        self.assertEqual(active.symbol_label.text(), "●")
        self.assertEqual(active.state_label.property("status"), "active")
        loading = widget.rows["discord"]
        self.assertEqual(loading.status, "loading")
        self.assertFalse(loading.spinner.isHidden())
        self.assertTrue(loading.spinner.isRunning())
        disabled = widget.rows["youtube"]
        self.assertEqual(disabled.symbol_label.text(), "○")
        error = widget.rows["tg-ws-proxy"]
        self.assertEqual(error.symbol_label.text(), "×")
        self.assertEqual(error.state_label.property("status"), "error")
        # Theme switch propagates to rows/spinner without rebuilding.
        light_tokens = resolve_tokens("light", "#3b82f6")
        widget.set_theme_tokens(light_tokens)
        self.assertEqual(active._tokens.accent, "#3b82f6")
        self.assertEqual(active.spinner._accent.name(), "#3b82f6")


if __name__ == "__main__":
    unittest.main()
