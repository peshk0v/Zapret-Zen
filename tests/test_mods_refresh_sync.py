"""Mods page backend request synchronization tests."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

QT_ERROR: Exception | None = None
try:
    from PySide6.QtCore import QCoreApplication, QEvent, QObject
    from PySide6.QtWidgets import QApplication
except Exception as error:  # pragma: no cover - depends on environment
    QT_ERROR = error
else:
    try:
        from zapret_zen.ui.main_window import MainWindow
    except Exception as error:  # pragma: no cover - missing app dependencies
        QT_ERROR = error


class _Logger:
    def __init__(self) -> None:
        self.entries: list[tuple[str, str, dict]] = []

    def log(self, level: str, message: str, **context: object) -> None:
        self.entries.append((level, message, dict(context)))


@unittest.skipIf(QT_ERROR is not None, f"UI import failed: {QT_ERROR}")
class ModsRefreshSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def setUp(self) -> None:
        self._harnesses: list[ModsRefreshSyncTests._Harness] = []

    def tearDown(self) -> None:
        # Timers are children of each local harness; stop and flush their
        # deferred deletions while strong references still exist so later Qt
        # tests in the same process never see a stale timer firing.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        for harness in self._harnesses:
            for timer in list(harness._page_refresh_timers.values()):
                try:
                    timer.stop()
                    timer.deleteLater()
                except Exception:
                    pass
            harness._page_refresh_timers.clear()
            harness._page_refresh_queued.clear()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self._harnesses.clear()
        self.app.processEvents()

    def _new_harness(self) -> "ModsRefreshSyncTests._Harness":
        harness = self._Harness()
        self._harnesses.append(harness)
        return harness

    class _Harness(QObject):
        refresh_mods = MainWindow.refresh_mods
        _request_page_refresh = MainWindow._request_page_refresh
        _begin_page_refresh_request = MainWindow._begin_page_refresh_request
        _cancel_page_refresh_timer = MainWindow._cancel_page_refresh_timer
        _clear_page_refresh_request = MainWindow._clear_page_refresh_request
        _finish_page_refresh_request = MainWindow._finish_page_refresh_request
        _on_page_refresh_timeout = MainWindow._on_page_refresh_timeout
        PAGE_REFRESH_TIMEOUT_MS = 60_000

        def __init__(self) -> None:
            super().__init__()
            self.context = SimpleNamespace(backend=object(), logging=_Logger())
            self._page_payload_cache: dict[str, object] = {}
            self._page_refresh_in_progress: set[str] = set()
            self._page_refresh_queued: set[str] = set()
            self._page_refresh_tokens: dict[str, int] = {}
            self._page_refresh_timers: dict[str, object] = {}
            self._page_refresh_tasks: dict[str, tuple[str, int]] = {}
            self._page_refresh_actions: dict[str, str] = {}
            self._page_refresh_started_at: dict[str, float] = {}
            self._mods_catalog_loading = True
            self.submitted: list[tuple[str, dict, str | None]] = []
            self.refreshed: list[object] = []
            self._task_counter = 0

        def _submit_backend_task(
            self,
            action: str,
            payload: dict[str, object] | None = None,
            *,
            action_id: str | None = None,
        ) -> str:
            self._task_counter += 1
            task_id = f"task-{self._task_counter}"
            self.submitted.append((action, dict(payload or {}), action_id))
            self._page_refresh_tasks[task_id] = ("mods", self._page_refresh_tokens["mods"])
            return task_id

        def refresh_mods(self, payload: object | None = None) -> None:
            self.refreshed.append(payload)

        def _update_mods_cache_from_payload(self, payload: object, *, refresh: bool = False) -> None:
            pass

        def _mark_dirty(self, *sections: str) -> None:
            pass

    def test_overlapping_mods_refresh_is_coalesced_and_completed(self) -> None:
        harness = self._new_harness()
        harness._request_page_refresh("mods")
        self.assertEqual(len(harness.submitted), 1)
        self.assertEqual(harness.submitted[0][0], "load_mods_payload")
        self.assertIn("mods", harness._page_refresh_in_progress)
        first_token = harness._page_refresh_tokens["mods"]

        # A second refresh while the first request is pending is queued, not
        # dropped and not duplicated.
        harness._request_page_refresh("mods")
        self.assertEqual(len(harness.submitted), 1)
        self.assertIn("mods", harness._page_refresh_queued)
        self.assertTrue(
            any("Page refresh queued" in message for _level, message, _ctx in harness.context.logging.entries)
        )

        accepted = harness._finish_page_refresh_request(
            "mods", first_token, {"index": [], "installed": {}}, success=True
        )
        self.assertTrue(accepted)
        self.assertNotIn("mods", harness._page_refresh_in_progress)
        self.app.processEvents()
        self.assertEqual(len(harness.submitted), 2)
        self.assertEqual(harness._page_refresh_tokens["mods"], first_token + 1)
        self.assertNotIn("mods", harness._page_refresh_queued)

    def test_timeout_clears_pending_state_and_allows_a_new_request(self) -> None:
        harness = self._new_harness()
        harness._request_page_refresh("mods")
        token = harness._page_refresh_tokens["mods"]
        self.assertIn("mods", harness._page_refresh_in_progress)

        harness._on_page_refresh_timeout("mods", token)
        self.assertNotIn("mods", harness._page_refresh_in_progress)
        self.assertFalse(harness._mods_catalog_loading)
        self.assertTrue(
            any(
                level == "warning"
                and "timed out" in message
                and ctx.get("action_id") == "load_mods_payload"
                for level, message, ctx in harness.context.logging.entries
            )
        )

        harness._request_page_refresh("mods")
        self.assertEqual(len(harness.submitted), 2)
        self.assertGreater(harness._page_refresh_tokens["mods"], token)

    def test_stale_response_does_not_clear_a_newer_request(self) -> None:
        harness = self._new_harness()
        harness._request_page_refresh("mods")
        first_token = harness._page_refresh_tokens["mods"]
        harness._on_page_refresh_timeout("mods", first_token)
        harness._request_page_refresh("mods")
        second_token = harness._page_refresh_tokens["mods"]
        self.assertNotEqual(first_token, second_token)

        accepted = harness._finish_page_refresh_request(
            "mods", first_token, {"index": [], "installed": {}}, success=True
        )
        self.assertFalse(accepted)
        self.assertIn("mods", harness._page_refresh_in_progress)
        self.assertEqual(harness._page_refresh_tokens["mods"], second_token)

    def test_failed_request_releases_in_progress(self) -> None:
        harness = self._new_harness()
        harness._request_page_refresh("mods")
        token = harness._page_refresh_tokens["mods"]
        harness._finish_page_refresh_request("mods", token, None, success=False)
        self.assertNotIn("mods", harness._page_refresh_in_progress)
        harness._request_page_refresh("mods")
        self.assertEqual(len(harness.submitted), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
