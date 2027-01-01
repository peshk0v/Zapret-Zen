"""Startup auto-update of installed catalog mods."""

from __future__ import annotations

import inspect
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.domain.models import InstalledMod
from zapret_zen.services.mods import ModsManager

QT_ERROR: Exception | None = None
try:
    from PySide6.QtWidgets import QApplication
except Exception as error:  # pragma: no cover - depends on local Qt
    QT_ERROR = error


class _Storage:
    def __init__(self, root: Path) -> None:
        self.paths = SimpleNamespace(
            cache_dir=root / "cache",
            data_dir=root / "data",
            mods_dir=root / "mods",
        )
        self.paths.cache_dir.mkdir(parents=True, exist_ok=True)
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        self.paths.mods_dir.mkdir(parents=True, exist_ok=True)
        self.writes: list[tuple[Path, object]] = []

    def read_json(self, path: Path, default: object = None) -> object:
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:
            return default

    def write_json(self, path: Path, payload: object) -> None:
        self.writes.append((Path(path), payload))
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class _Settings:
    def __init__(self) -> None:
        self.updates: list[dict] = []

    def update(self, **changes: object) -> None:
        self.updates.append(dict(changes))


class CatalogUpdateLogicTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.storage = _Storage(self.root)
        self.settings = _Settings()
        self.manager = object.__new__(ModsManager)
        self.manager.storage = self.storage
        self.manager.settings = self.settings
        self.manager.logging = SimpleNamespace(log=lambda *args, **kwargs: None)
        self.manager.merge = SimpleNamespace(rebuild=lambda: None)
        self.manager._installed_path = self.storage.paths.data_dir / "installed_mods.json"
        self.manager._embedded_catalog_cache = {
            "canva_hub-20260818130000": {
                "id": "canva_hub-20260818130000",
                "name": "Canva Fix",
                "description": "Canva",
                "author": "peshk0v",
                "version": "1.1.0",
                "source_url": "https://github.com/peshk0v/Zapret-Mods",
            }
        }
        self.mod_dir = self.storage.paths.mods_dir / "canva_hub-20260818130000"
        self.mod_dir.mkdir(parents=True, exist_ok=True)
        (self.mod_dir / "mod.json").write_text(
            json.dumps(
                {
                    "id": "canva_hub-20260818130000",
                    "name": "Canva Fix",
                    "author": "peshk0v",
                    "description": "Canva updated",
                    "version": "1.1.0",
                }
            ),
            encoding="utf-8",
        )
        self.entry = InstalledMod(
            id="canva_hub-20260818130000",
            version="1.0.0",
            path=str(self.mod_dir),
            name="Canva Fix",
            author="peshk0v",
            description="Canva",
            source_url="https://github.com/peshk0v/Zapret-Mods",
            enabled=True,
            source_type="zapret_bundle",
            emoji="🎨",
        )
        self.manager.list_installed = lambda: [self.entry]  # type: ignore[method-assign]
        self.manager.apply_declared_settings = lambda mod_id: False  # type: ignore[method-assign]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_check_mod_updates_reports_catalog_version_change(self) -> None:
        checks = self.manager.check_mod_updates()
        check = checks[0]
        self.assertEqual(check["id"], "canva_hub-20260818130000")
        self.assertTrue(check["has_update"])
        self.assertEqual(check["catalog_version"], "1.1.0")
        self.assertNotIn("skip_reason", check)

    def test_update_mod_syncs_catalog_metadata_without_download(self) -> None:
        result = self.manager.update_mod("canva_hub-20260818130000")
        self.assertTrue(result["updated"])
        self.assertEqual(result["old_version"], "1.0.0")
        self.assertEqual(result["new_version"], "1.1.0")
        installed_writes = [
            payload
            for path, payload in self.storage.writes
            if path == self.manager._installed_path
        ]
        self.assertTrue(installed_writes)
        stored = installed_writes[-1][0]
        self.assertEqual(stored["version"], "1.1.0")
        self.assertTrue(stored["enabled"])
        self.assertEqual(stored["description"], "Canva updated")


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class StartupModUpdateUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app
        from zapret_zen.ui.main_window import MainWindow

        cls.MainWindow = MainWindow

    def _fake_window(self, *, backend: object | None = None) -> SimpleNamespace:
        return SimpleNamespace(
            context=SimpleNamespace(
                backend=backend,
                logging=SimpleNamespace(log=mock.Mock()),
            ),
            _mods_auto_update_started=False,
            _submit_backend_task=mock.Mock(return_value="task-1"),
        )

    def test_startup_mod_update_timer_is_scheduled(self) -> None:
        init_source = inspect.getsource(self.MainWindow.__init__)
        self.assertIn("QTimer.singleShot(5200, self._auto_update_mods_on_start)", init_source)

    def test_auto_update_mods_on_start_submits_silent_update_once(self) -> None:
        window = self._fake_window(backend=object())
        self.MainWindow._auto_update_mods_on_start(window)
        window._submit_backend_task.assert_called_once_with(
            "silent_update_mods",
            {},
            action_id="__silent_mod_updates__",
        )
        self.assertTrue(window._mods_auto_update_started)
        self.MainWindow._auto_update_mods_on_start(window)
        window._submit_backend_task.assert_called_once()

    def test_auto_update_mods_on_start_waits_for_backend_attachment(self) -> None:
        window = self._fake_window(backend=None)
        with mock.patch("zapret_zen.ui.main_window.QTimer.singleShot") as single_shot:
            self.MainWindow._auto_update_mods_on_start(window)
        window._submit_backend_task.assert_not_called()
        self.assertFalse(window._mods_auto_update_started)
        single_shot.assert_called_once()
        self.assertEqual(single_shot.call_args.args[0], 300)


if __name__ == "__main__":
    unittest.main(verbosity=2)
