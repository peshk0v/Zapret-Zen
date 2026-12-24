"""Advanced Settings routing controls: scheduler, optimization, payload."""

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
    from PySide6.QtWidgets import QApplication
except Exception as error:  # pragma: no cover
    QT_ERROR = error
else:
    try:
        from zapret_zen.ui.main_window import _RoutingSettingsMixin
    except Exception as error:  # pragma: no cover
        QT_ERROR = error


class _Settings:
    def __init__(self) -> None:
        self.data = SimpleNamespace(
            routing_rules=[],
            selected_zapret_general="",
            routing_settings={
                "auto_apply": True,
                "periodic_optimization_enabled": True,
                "schedule": {
                    "run_on_startup": True,
                    "periodic_enabled": True,
                    "interval_minutes": 60,
                },
            },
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
    def __init__(self) -> None:
        self._settings = _Settings()
        self.context = SimpleNamespace(settings=self._settings, backend=None)
        self._general_options_cache = []
        self._routing_sections = {}
        self._routing_loading = False

    def _t(self, ru: str, en: str = "") -> str:
        return en or ru


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class RoutingControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_controls_load_and_persist_without_api(self) -> None:
        harness = _Harness()
        page, _ctrl = harness._build_routing_settings_page()
        self.assertIsNotNone(page)
        self.assertTrue(harness._routing_auto_apply.isChecked())
        self.assertTrue(harness._routing_periodic_optimization.isChecked())
        self.assertEqual(harness._routing_interval_spin.value(), 60)

        harness._routing_periodic_optimization.setChecked(False)
        harness._routing_interval_spin.setValue(120)
        harness._routing_auto_apply.setChecked(False)
        payload = harness._routing_controls_payload()
        self.assertFalse(payload["auto_apply"])
        self.assertFalse(payload["periodic_optimization_enabled"])
        self.assertEqual(payload["schedule"]["interval_minutes"], 120)
        stored = harness._settings.data.routing_settings
        self.assertFalse(stored["periodic_optimization_enabled"])
        self.assertEqual(stored["schedule"]["interval_minutes"], 120)

    def test_controls_send_set_settings_params_with_revision(self) -> None:
        harness = _Harness()
        harness.page, _ctrl = harness._build_routing_settings_page()
        calls: list[dict] = []

        class _Client:
            available = True

            def supports(self, method=None):
                return True

            def set_settings(self, params, **kwargs):
                calls.append(dict(params))
                done = kwargs.get("on_done")
                if done:
                    done(dict(params))

        harness._routing_api = _Client()
        harness._routing_api_revision = 7
        harness._routing_periodic_checks.setChecked(False)
        self.assertTrue(calls)
        self.assertEqual(calls[-1]["expected_revision"], 7)
        self.assertFalse(calls[-1]["schedule"]["periodic_enabled"])


if __name__ == "__main__":
    unittest.main()
