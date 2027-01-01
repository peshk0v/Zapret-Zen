"""Stage 3: Mods Manager catalog, configuration, routing and domain tests."""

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
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

QT_ERROR: Exception | None = None
try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QDialog,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )
except Exception as error:  # pragma: no cover - depends on environment
    QT_ERROR = error
else:
    try:
        from zapret_zen.ui import main_window as main_window_module
        from zapret_zen.ui.main_window import MainWindow
        from zapret_zen.ui.mods_view import (
            MOD_CATEGORY_LABELS,
            ModCatalogCategory,
            ModCatalogEntry,
            ModIconFrame,
            ModStatusSpinner,
            ModsCatalogWidget,
            mod_category_id,
            normalize_mod_domain_list,
            split_mod_domains_text,
        )
        from zapret_zen.ui.theme import build_stylesheet, resolve_design_tokens
    except Exception as error:  # pragma: no cover - missing app dependencies
        QT_ERROR = error


class _Settings:
    def __init__(self, **values: object) -> None:
        defaults = {
            "theme": "dark",
            "accent_color": "#bfc3c9",
            "language": "en",
            "selected_service_ids": [],
            "favorite_service_ids": [],
            "selected_zapret_general": "base|general.bat",
            "routing_rules": [],
            "routing_settings": {},
            "pending_mod_welcome": {},
            "seen_mod_welcomes": {},
        }
        defaults.update(values)
        self.data = SimpleNamespace(**defaults)
        self.updates: list[dict] = []

    def get(self) -> SimpleNamespace:
        return self.data

    def update(self, **changes: object) -> SimpleNamespace:
        self.updates.append(dict(changes))
        for key, value in changes.items():
            setattr(self.data, key, value)
        return self.data


class _FakeDialog(QDialog):
    instances: list["_FakeDialog"] = []

    def __init__(self, parent, context, title: str) -> None:
        super().__init__()
        self.title = title
        self.body_layout = QVBoxLayout(self)
        self.setObjectName("FakeModDetails")
        _FakeDialog.instances.append(self)

    def exec(self) -> int:
        return 0

    def accept(self) -> None:
        pass

    def prepare_and_center(self) -> None:
        pass


class _FakeClient:
    available = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, list[str], int | None]] = []
        self.next_config: dict = {
            "revision": 6,
            "rules": [],
            "service_modes": {},
        }

    def supports(self, method: str | None = None) -> bool:
        return True

    def set_service_mode(
        self,
        service_id,
        mode,
        *,
        strategy_id="",
        sections=None,
        expected_revision=None,
        on_done=None,
        on_error=None,
    ):
        self.calls.append(
            (str(service_id), str(mode), str(strategy_id), list(sections or []), expected_revision)
        )
        if on_done is not None:
            on_done({"state": {"config": copy.deepcopy(self.next_config)}})
        return "call-1"


class _ModsHarness:
    _t = lambda self, ru: None  # replaced below
    _obj_field = staticmethod(MainWindow._obj_field)
    _mod_installed_entry = MainWindow._mod_installed_entry
    _mod_index_entry = MainWindow._mod_index_entry
    _mod_metadata = MainWindow._mod_metadata
    _mod_id_from_service = staticmethod(MainWindow._mod_id_from_service)
    _mod_service_id = MainWindow._mod_service_id
    _read_mod_service_domains = MainWindow._read_mod_service_domains
    _mod_version_tuple = staticmethod(MainWindow._mod_version_tuple)
    _mod_manifest = MainWindow._mod_manifest
    _mod_compatibility_error = MainWindow._mod_compatibility_error
    _mod_icon_path = MainWindow._mod_icon_path
    _mod_manifest_settings = staticmethod(MainWindow._mod_manifest_settings)
    _mods_catalog_data = MainWindow._mods_catalog_data
    _mods_catalog_entry = MainWindow._mods_catalog_entry
    _refresh_mods_catalog_view = MainWindow._refresh_mods_catalog_view
    _update_mods_cache_from_payload = MainWindow._update_mods_cache_from_payload
    refresh_mods = MainWindow.refresh_mods
    _on_mod_toggle_requested = MainWindow._on_mod_toggle_requested
    _on_mod_install_requested = MainWindow._on_mod_install_requested
    _toggle_mod_by_id = MainWindow._toggle_mod_by_id
    _mod_strategy_options = MainWindow._mod_strategy_options
    _mod_strategy_needs_selection = MainWindow._mod_strategy_needs_selection
    _mod_strategy_targets = MainWindow._mod_strategy_targets
    _mod_strategy_defaults = MainWindow._mod_strategy_defaults
    _queue_mod_strategy_selection = MainWindow._queue_mod_strategy_selection
    _pump_mod_strategy_selection = MainWindow._pump_mod_strategy_selection
    _start_mod_strategy_selection = MainWindow._start_mod_strategy_selection
    _on_mod_strategy_benchmark_done = MainWindow._on_mod_strategy_benchmark_done
    _service_mode_for = MainWindow._service_mode_for
    _service_route_meta = MainWindow._service_route_meta
    _service_always_apply = MainWindow._service_always_apply
    _service_catalog_record = MainWindow._service_catalog_record
    _service_domains = MainWindow._service_domains
    _service_test_targets = MainWindow._service_test_targets
    _service_effective_strategy = MainWindow._service_effective_strategy
    _selected_service_ids = lambda self: list(self.context.settings.get().selected_service_ids)
    _routing_default_strategy = lambda self: "base|general.bat"
    _set_label_state = MainWindow._set_label_state
    _show_mod_details = MainWindow._show_mod_details
    _show_mod_welcome_once = lambda self: None
    _sync_mod_services_from_mods = lambda self: None
    refresh_services = lambda self: None
    _refresh_services_catalog_view = lambda self: None
    _open_mod_editor = lambda self, mod_id: None
    _request_mod_export = lambda self, mod_id: None
    _remove_mod_with_confirmation = lambda self, mod_id: None

    def _t(self, ru: str, en: str = "") -> str:
        return en or ru

    def __init__(self, **settings_kwargs: object) -> None:
        self.context = SimpleNamespace(
            settings=_Settings(**settings_kwargs),
            paths=SimpleNamespace(ui_assets_dir=ROOT / "ui_assets"),
            logging=SimpleNamespace(log=lambda *args, **kwargs: None),
            backend=None,
        )
        self._mods_index_cache: list[object] = []
        self._mods_installed_cache: dict[str, object] = {}
        self._mods_catalog_loading = False
        self._mods_catalog_view: ModsCatalogWidget | None = None
        self._mods_count_label: QLabel | None = None
        self._mods_enabled_label: QLabel | None = None
        self._pending_mod_add_ids: set[str] = set()
        self._mods_pending_ids: set[str] = set()
        self._pending_mod_strategy_mods: set[str] = set()
        self._mod_strategy_benchmark: dict[str, object] | None = None
        self._mod_strategy_benchmark_queue: list[str] = []
        self._mod_strategy_benchmark_task_id: str | None = None
        self._routing_api_config = {"rules": [], "service_modes": {}}
        self._routing_api_revision = 5
        self._routing_strategy_options: list[dict] = []
        self._general_options_cache: list[dict] = []
        self._catalog_services: list[dict] = []
        self.task_calls: list[tuple[str, dict, str | None]] = []
        self.backend_calls: list[tuple[str, dict]] = []
        self.marked_dirty: list[tuple[str, ...]] = []
        self.applied_configs: list[dict] = []
        self.install_calls: list[str] = []
        self.next_backend_payload: dict = {}
        self.next_backend_error: str = ""
        self._backend_tasks: dict[str, str] = {}
        self._backend_callbacks: dict[str, object] = {}

    def _submit_backend_task(self, action: str, payload: dict | None = None, *, action_id: str | None = None) -> str:
        self.task_calls.append((action, dict(payload or {}), action_id))
        task_id = f"task-{len(self.task_calls)}"
        self._backend_tasks[task_id] = action_id or action
        return task_id

    def _set_zapret_restart_active(self, active: bool, *, task_id: str = "") -> None:
        return None

    def _backend_error_source(self, action: str, fallback: str = "") -> str:
        return "mods"

    def _friendly_backend_error(self, error: str, *, source: str, action: str = "") -> str:
        return str(error)

    def _backend_error_title(self, source: str) -> str:
        return "Mods error"

    def _toast_notification(self, *args, **kwargs) -> None:
        return None

    def _show_error(self, *args, **kwargs) -> None:
        return None

    def _submit_backend_call(self, action, payload, on_done, on_error=None) -> str:
        self.backend_calls.append((action, dict(payload or {})))
        if self.next_backend_error:
            if on_error is not None:
                on_error(self.next_backend_error)
        else:
            if on_done is not None:
                on_done(copy.deepcopy(self.next_backend_payload))
        return f"call-{len(self.backend_calls)}"

    def _install_mod_from_catalog(self, mod_id: str) -> None:
        self.install_calls.append(str(mod_id))

    def _apply_api_routing_config(self, config) -> None:
        self.applied_configs.append(dict(config))
        self._routing_api_config = dict(config)

    def _mark_dirty(self, *sections: str) -> None:
        self.marked_dirty.append(tuple(sections))

    def _get_routing_api(self):
        return getattr(self, "client", None)


def _write_mod(root: Path, mod_id: str, manifest: dict, *, lists: dict[str, str] | None = None, favicon: bool = False) -> Path:
    mod_dir = root / mod_id
    (mod_dir / "lists").mkdir(parents=True, exist_ok=True)
    (mod_dir / "mod.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    for name, content in (lists or {}).items():
        (mod_dir / "lists" / name).write_text(content, encoding="utf-8")
    if favicon:
        from PySide6.QtGui import QPixmap

        pixmap = QPixmap(16, 16)
        pixmap.fill(Qt.GlobalColor.transparent)
        pixmap.save(str(mod_dir / "favicon.png"))
    return mod_dir


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class ModsCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.harness = _ModsHarness()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _install(self, mod_id: str, manifest: dict, *, enabled: bool, lists: dict[str, str] | None = None, favicon: bool = False, path: Path | None = None) -> Path:
        mod_dir = path or _write_mod(self.root, mod_id, manifest, lists=lists, favicon=favicon)
        self.harness._mods_installed_cache[mod_id] = {
            "id": mod_id,
            "name": manifest.get("name", mod_id),
            "description": manifest.get("description", ""),
            "author": manifest.get("author", ""),
            "version": manifest.get("version", "1.0.0"),
            "path": str(mod_dir),
            "enabled": enabled,
        }
        return mod_dir

    def test_catalog_groups_mods_and_distinguishes_states(self) -> None:
        self._install(
            "fortnite",
            {
                "schema": "zapret-zen-mod-v2",
                "core": "zapret2",
                "min_app_version": "1.0.0",
                "name": "Fortnite Mod",
                "description": "Epic fix",
                "author": "goshkow",
                "version": "1.0.0",
                "category": "gaming",
                "domains": ["custom.example"],
                "settings": {"ipset_mode": "any"},
            },
            enabled=True,
            lists={"targets.txt": "forknite.example\n"},
            favicon=True,
        )
        self._install(
            "workplace-fix",
            {
                "schema": "zapret-zen-mod-v2",
                "core": "zapret2",
                "name": "Workplace Fix",
                "category": "workplace",
            },
            enabled=False,
            lists={"list-general.txt": "docs.example\n"},
        )
        self._install(
            "legacy-core",
            {"schema": "zapret-zen-mod-v2", "core": "zapret", "name": "Legacy", "category": "gaming"},
            enabled=False,
            lists={"targets.txt": "legacy.example\n"},
        )
        self._install(
            "missing-files",
            {"schema": "zapret-zen-mod-v2", "core": "zapret2", "name": "Missing"},
            enabled=False,
            path=self.root / "does-not-exist",
        )
        self.harness._mods_index_cache = [
            {
                "id": "canva_hub-1",
                "name": "Canva Fix",
                "description": "Canva domains",
                "version": "1.0.0",
                "author": "peshk0v",
                "category": "workplace",
                "core": "zapret2",
                "schema": "zapret-zen-mod-v2",
            },
            {
                "id": "future-mod",
                "name": "Future Mod",
                "category": "gaming",
                "core": "zapret2",
                "min_app_version": "99.0.0",
            },
            {"id": "Shizapret-Mod", "name": "Shizapret MOD", "category": "gaming"},
        ]

        categories = {cat.id: cat for cat in self.harness._mods_catalog_data()}
        entries = {
            entry.id: entry
            for category in categories.values()
            for entry in category.entries
        }
        self.assertNotIn("Shizapret-Mod", entries)
        self.assertEqual(entries["fortnite"].state, "enabled")
        self.assertEqual(entries["workplace-fix"].state, "disabled")
        self.assertEqual(entries["canva_hub-1"].state, "available")
        self.assertEqual(entries["legacy-core"].state, "unavailable")
        self.assertIn("Unsupported core", entries["legacy-core"].compatibility_error)
        self.assertEqual(entries["missing-files"].state, "unavailable")
        self.assertIn("missing", entries["missing-files"].compatibility_error.lower())
        self.assertEqual(entries["future-mod"].state, "unavailable")
        self.assertIn("99.0.0", entries["future-mod"].compatibility_error)
        self.assertEqual(entries["fortnite"].category_id, "gaming")
        self.assertEqual(entries["workplace-fix"].category_id, "apps")
        self.assertEqual(entries["fortnite"].custom_domains, ("custom.example",))
        self.assertIn("forknite.example", entries["fortnite"].detected_domains)
        self.assertEqual(entries["fortnite"].settings, {"ipset_mode": "any"})
        for entry in entries.values():
            self.assertTrue(entry.icon_path.endswith("mod.svg"), entry.id)
            self.assertTrue(Path(entry.icon_path).is_file(), entry.icon_path)
        mod_svg = Path(entries["fortnite"].icon_path).read_text(encoding="utf-8")
        self.assertIn("<svg", mod_svg)
        self.assertIn("currentColor", mod_svg)
        self.assertIn("gaming", categories)
        self.assertIn("apps", categories)

    def test_widget_rows_statuses_spinner_icons_and_theme(self) -> None:
        widget = ModsCatalogWidget(translator=lambda ru, en="": en or ru)
        enabled = ModCatalogEntry(id="enabled", name="Enabled Mod", description="Works", installed=True, enabled=True, state="enabled", icon_path=str(ROOT / "ui_assets" / "service_icons" / "mods.png"))
        disabled = ModCatalogEntry(id="disabled", name="Disabled Mod", installed=True, enabled=False, state="disabled", icon_path=enabled.icon_path)
        available = ModCatalogEntry(id="available", name="Available Mod", installed=False, state="available", icon_path=enabled.icon_path)
        unavailable = ModCatalogEntry(id="unavailable", name="Unavailable Mod", available=False, state="unavailable", compatibility_error="Unsupported core", icon_path=enabled.icon_path)
        loading = ModCatalogEntry(id="loading", name="Loading Mod", installed=True, state="loading", icon_path=enabled.icon_path)
        widget.set_data(
            [
                ModCatalogCategory(
                    "gaming",
                    "Gaming",
                    "Game fixes",
                    (enabled, disabled, available, unavailable, loading),
                )
            ]
        )
        self.assertIsNotNone(widget.section_for("ModsCategory_gaming"))
        rows = {mod_id: widget.row_for(mod_id) for mod_id in ("enabled", "disabled", "available", "unavailable", "loading")}
        self.assertTrue(all(row is not None for row in rows.values()))
        self.assertEqual(rows["enabled"]._status_label.text(), "ENABLED")
        self.assertEqual(rows["disabled"]._status_label.text(), "DISABLED")
        self.assertEqual(rows["available"]._status_label.text(), "AVAILABLE")
        self.assertEqual(rows["unavailable"]._status_label.text(), "UNAVAILABLE")
        self.assertEqual(rows["loading"]._status_label.text(), "LOADING...")
        self.assertFalse(rows["enabled"]._spinner.isRunning())
        self.assertTrue(rows["loading"]._spinner.isRunning())
        self.assertFalse(rows["loading"]._toggle_btn.isEnabled())
        self.assertTrue(rows["enabled"]._toggle_btn.isChecked())
        self.assertEqual(rows["enabled"]._toggle_btn.text(), "ON")
        self.assertEqual(rows["disabled"]._toggle_btn.text(), "OFF")
        self.assertEqual(rows["available"]._toggle_btn.text(), "INSTALL")
        self.assertGreater(rows["available"]._toggle_btn.width(), rows["enabled"]._toggle_btn.width())
        self.assertFalse(rows["unavailable"]._toggle_btn.isEnabled())
        self.assertEqual(rows["enabled"].property("class"), "modRow")
        self.assertIsInstance(rows["enabled"]._icon_frame, ModIconFrame)
        events: list[tuple] = []
        widget.details_requested.connect(lambda mid: events.append(("details", mid)))
        widget.toggle_requested.connect(lambda mid, val: events.append(("toggle", mid, val)))
        widget.install_requested.connect(lambda mid: events.append(("install", mid)))
        rows["enabled"]._toggle_btn.click()
        rows["available"]._toggle_btn.click()
        QTest.mouseClick(rows["enabled"], Qt.MouseButton.LeftButton)
        self.assertIn(("toggle", "enabled", False), events)
        self.assertIn(("install", "available"), events)
        self.assertIn(("details", "enabled"), events)

        light = resolve_design_tokens("light", "#22c55e")
        widget.set_tokens(light)
        self.assertEqual(rows["enabled"]._icon_frame._tokens.accent, "#22c55e")
        self.assertTrue(rows["enabled"]._icon_frame._tokens.is_light)
        self.assertEqual(rows["enabled"]._spinner._accent.name(), "#22c55e")

        svg_path = rows["loading"]._spinner.svg_path()
        self.assertTrue(svg_path.endswith("status_loading.svg"))
        self.assertTrue(Path(svg_path).is_file())
        self.assertIn("<svg", Path(svg_path).read_text(encoding="utf-8"))

        loading_widget = ModsCatalogWidget(translator=lambda ru, en="": en or ru)
        loading_widget.set_data([], loading=True)
        loading_section = loading_widget.findChild(QWidget, "ModsLoadingSection")
        self.assertIsNotNone(loading_section)
        spinner = loading_section.findChild(ModStatusSpinner)
        self.assertIsNotNone(spinner)
        self.assertTrue(spinner.isRunning())

        widget.set_filter("available")
        self.assertFalse(widget.section_for("ModsCategory_gaming").isHidden())
        self.assertTrue(rows["enabled"].isHidden())
        self.assertFalse(rows["available"].isHidden())
        widget.set_filter("no-such-mod")
        self.assertTrue(widget.section_for("ModsCategory_gaming").isHidden())
        self.assertFalse(widget.findChild(QLabel, "ModsEmptySearchLabel").isHidden())
        widget.set_filter("")
        self.assertFalse(widget.section_for("ModsCategory_gaming").isHidden())

    def test_domain_helpers_and_category_mapping(self) -> None:
        self.assertEqual(mod_category_id("gaming"), "gaming")
        self.assertEqual(mod_category_id("workplace"), "apps")
        self.assertEqual(mod_category_id("platform"), "system")
        self.assertEqual(mod_category_id("unknown"), "other")
        for key in MOD_CATEGORY_LABELS:
            self.assertIn(key, {"gaming", "streaming", "apps", "system", "other"})
        valid, invalid = split_mod_domains_text("Example.COM, *.CDN.example.com.\nbad domain bad_domain")
        self.assertEqual(valid, ["example.com", "cdn.example.com"])
        self.assertEqual(invalid, ["bad", "domain", "bad_domain"])
        valid_list, invalid_list = normalize_mod_domain_list(["Example.com", "https://x.example/path", "bad_domain"])
        self.assertEqual(valid_list, ["example.com", "x.example"])
        self.assertEqual(invalid_list, ["bad_domain"])

    def test_toggle_and_install_actions_reach_backend(self) -> None:
        mod_dir = self._install(
            "demo",
            {"schema": "zapret-zen-mod-v2", "core": "zapret2", "name": "Demo"},
            enabled=True,
            lists={"targets.txt": "demo.example\n"},
        )
        self.harness._on_mod_toggle_requested("demo", False)
        self.assertEqual(self.harness.task_calls[-1][0], "toggle_mod")
        self.assertEqual(self.harness.task_calls[-1][1], {"mod_id": "demo"})
        self.assertIn("demo", self.harness._mods_pending_ids)
        self.assertFalse(self.harness._mods_installed_cache["demo"]["enabled"])
        # Backend failure clears the loading marker.
        main_window_module.MainWindow._on_backend_task_failed(
            self.harness,
            {"id": "task-1", "action": "toggle_mod", "action_id": "mod:demo", "payload": {"mod_id": "demo"}},
        )
        self.assertNotIn("demo", self.harness._mods_pending_ids)

        self.harness._mods_index_cache = [
            {"id": "available-mod", "name": "Available", "category": "gaming", "core": "zapret2"}
        ]
        self.harness._on_mod_install_requested("available-mod")
        self.assertEqual(self.harness.install_calls, ["available-mod"])
        self.assertIn("available-mod", self.harness._pending_mod_add_ids)

        self.harness._mods_index_cache.append(
            {"id": "bad-mod", "name": "Bad", "category": "gaming", "core": "zapret"}
        )
        self.harness._on_mod_install_requested("bad-mod")
        self.assertEqual(self.harness.install_calls, ["available-mod"])


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class ModDetailsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def setUp(self) -> None:
        _FakeDialog.instances.clear()
        self._original_dialog = main_window_module.AppDialog
        main_window_module.AppDialog = _FakeDialog
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.harness = _ModsHarness(selected_service_ids=["mod:demo"])
        self.mod_dir = _write_mod(
            self.root,
            "demo",
            {
                "schema": "zapret-zen-mod-v2",
                "core": "zapret2",
                "id": "demo",
                "name": "Demo Mod",
                "description": "Demo modification description",
                "author": "author",
                "version": "1.2.3",
                "category": "gaming",
                "domains": ["custom.example"],
                "settings": {"ipset_mode": "none", "game_mode": "disabled"},
            },
            lists={"targets.txt": "demo.example\n"},
            favicon=True,
        )
        self.harness._mods_installed_cache["demo"] = {
            "id": "demo",
            "name": "Demo Mod",
            "description": "Demo modification description",
            "author": "author",
            "version": "1.2.3",
            "path": str(self.mod_dir),
            "enabled": True,
        }
        self.harness.client = _FakeClient()
        self.harness._routing_strategy_options = [
            {
                "id": "base|general.bat",
                "name": "general.bat",
                "sections": ["tcp:443", "udp:443"],
                "available": True,
            },
            {
                "id": "netzapret|Universal V14.bat",
                "name": "Universal V14.bat",
                "sections": ["tcp:443"],
                "available": True,
            },
        ]
        self.harness._routing_api_config = {
            "revision": 5,
            "global": {"strategy": {"kind": "zapret", "strategy_id": "base|general.bat"}, "manual": False},
            "rules": [
                {
                    "id": "service:mod:demo",
                    "service_id": "mod:demo",
                    "enabled": True,
                    "strategy": {
                        "kind": "zapret",
                        "strategy_id": "netzapret|Universal V14.bat",
                        "sections": ["tcp:443"],
                    },
                }
            ],
            "service_modes": {
                "mod:demo": {
                    "mode": "own",
                    "strategy_id": "netzapret|Universal V14.bat",
                    "sections": ["tcp:443"],
                }
            },
        }

    def tearDown(self) -> None:
        main_window_module.AppDialog = self._original_dialog
        self._tmp.cleanup()

    def _open(self, mod_id: str = "demo") -> _FakeDialog:
        MainWindow._show_mod_details(self.harness, mod_id)
        self.assertTrue(_FakeDialog.instances)
        return _FakeDialog.instances[-1]

    def test_details_show_metadata_integration_controls_and_disable(self) -> None:
        dialog = self._open()
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        self.assertTrue(any("Demo Mod" in text for text in labels))
        self.assertTrue(any("Demo modification description" in text for text in labels))
        self.assertTrue(any("ENABLED" in text for text in labels))
        self.assertTrue(any("Supported (zapret2)" in text for text in labels))
        self.assertTrue(any("mod:demo" in text for text in labels))
        toggle = dialog.findChild(QPushButton, "ModDetailsToggleButton")
        self.assertIsNotNone(toggle)
        self.assertEqual(toggle.text(), "Disable")
        toggle.click()
        self.assertEqual(self.harness.task_calls[-1][0], "toggle_mod")
        self.assertEqual(self.harness.task_calls[-1][1], {"mod_id": "demo"})
        self.assertFalse(self.harness._mods_installed_cache["demo"]["enabled"])
        self.assertEqual(toggle.text(), "Enable")

    def test_domain_configuration_validates_and_reaches_backend(self) -> None:
        dialog = self._open()
        input_widget = dialog.findChild(QPlainTextEdit, "ModDomainsInput")
        self.assertIsNotNone(input_widget)
        self.assertIn("custom.example", input_widget.toPlainText())
        save = dialog.findChild(QPushButton, "ModDomainsSaveButton")
        status = dialog.findChild(QLabel, "ModDomainsStatus") or getattr(dialog, "_mod_domains_status", None)
        self.assertIsNotNone(save)
        self.assertIsNotNone(status)

        input_widget.setPlainText("Example.COM\nbad_domain")
        save.click()
        self.assertEqual(self.harness.backend_calls, [])
        self.assertIn("bad_domain", status.text())
        self.assertEqual(status.property("state"), "error")

        input_widget.setPlainText("Example.COM\n*.CDN.example.com.\nBad domain")
        save.click()
        self.assertEqual(self.harness.backend_calls, [])
        self.assertIn("Bad", status.text())

        input_widget.setPlainText("Example.COM\n*.CDN.example.com.")
        save.click()
        self.assertEqual(len(self.harness.backend_calls), 1)
        action, payload = self.harness.backend_calls[0]
        self.assertEqual(action, "update_mod_config")
        self.assertEqual(payload["mod_id"], "demo")
        self.assertEqual(payload["domains"], ["example.com", "cdn.example.com"])
        self.assertEqual(status.property("state"), "active")
        self.assertIn("saved", status.text().lower())

        self.harness.next_backend_error = "Invalid domains: bad"
        input_widget.setPlainText("valid.example")
        save.click()
        self.assertEqual(status.property("state"), "error")
        self.assertIn("Invalid domains", status.text())

    def test_options_are_saved_through_core_action(self) -> None:
        dialog = self._open()
        combos = dialog.findChildren(QComboBox)
        ipset_combo = next((combo for combo in combos if combo.findData("none") >= 0), None)
        self.assertIsNotNone(ipset_combo)
        self.assertEqual(ipset_combo.currentData(), "none")
        index = ipset_combo.findData("any")
        self.assertGreaterEqual(index, 0)
        ipset_combo.setCurrentIndex(index)
        save = dialog.findChild(QPushButton, "ModOptionsSaveButton")
        self.assertIsNotNone(save)
        save.click()
        self.assertEqual(len(self.harness.backend_calls), 1)
        action, payload = self.harness.backend_calls[0]
        self.assertEqual(action, "update_mod_config")
        self.assertEqual(payload["mod_id"], "demo")
        self.assertEqual(payload["settings"]["zapret_ipset_mode"], "any")
        self.assertEqual(payload["settings"]["zapret_game_filter_mode"], "disabled")
        status = getattr(dialog, "_mod_options_status", None)
        self.assertIsNotNone(status)
        self.assertEqual(status.property("state"), "active")

    def test_mod_route_is_independent_and_sends_strategy_to_api(self) -> None:
        (self.mod_dir / "Demo.bat").write_text("@echo off\n", encoding="utf-8")
        self.harness._mods_installed_cache["demo"]["general_scripts"] = ["Demo.bat"]
        self.harness._routing_strategy_options.append(
            {
                "id": "demo|Demo.bat",
                "name": "Demo.bat",
                "bundle": "Demo Mod",
                "bundle_id": "demo",
                "path": str(self.mod_dir / "Demo.bat"),
                "sections": ["tcp:443", "udp:443"],
                "available": True,
            }
        )
        self.harness._routing_api_config = {
            "revision": 5,
            "global": {"strategy": {"kind": "zapret", "strategy_id": "base|general.bat"}, "manual": False},
            "rules": [
                {
                    "id": "service:mod:demo",
                    "service_id": "mod:demo",
                    "enabled": True,
                    "strategy": {
                        "kind": "zapret",
                        "strategy_id": "demo|Demo.bat",
                        "sections": ["tcp:443"],
                    },
                }
            ],
            "service_modes": {
                "mod:demo": {
                    "mode": "own",
                    "strategy_id": "demo|Demo.bat",
                    "sections": ["tcp:443"],
                }
            },
        }
        dialog = self._open()
        own_btn = next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "Own Route")
        general_btn = next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "General Route")
        self.assertTrue(own_btn.isChecked())
        combos = dialog.findChildren(QComboBox)
        strategy_combo = next(
            (combo for combo in combos if combo.findData("demo|Demo.bat") >= 0),
            None,
        )
        self.assertIsNotNone(strategy_combo)
        self.assertEqual(strategy_combo.currentData(), "demo|Demo.bat")
        self.assertEqual(strategy_combo.findData("netzapret|Universal V14.bat"), -1)
        sections = [
            box.text()
            for box in dialog.findChildren(QCheckBox)
            if box.text() in {"tcp:443", "udp:443"} and box.isChecked()
        ]
        self.assertEqual(sections, ["tcp:443"])
        save = dialog.findChild(QPushButton, "ModRoutingSaveButton")
        self.assertIsNotNone(save)
        save.click()
        self.assertEqual(len(self.harness.client.calls), 1)
        service_id, mode, strategy_id, sent_sections, revision = self.harness.client.calls[0]
        self.assertEqual(service_id, "mod:demo")
        self.assertEqual(mode, "own")
        self.assertEqual(strategy_id, "demo|Demo.bat")
        self.assertEqual(sent_sections, ["tcp:443"])
        self.assertEqual(revision, 5)
        self.assertTrue(self.harness.applied_configs)

        general_btn.click()
        save.click()
        service_id, mode, strategy_id, sent_sections, _revision = self.harness.client.calls[-1]
        self.assertEqual(service_id, "mod:demo")
        self.assertEqual(mode, "general")
        self.assertEqual(strategy_id, "")
        self.assertEqual(sent_sections, [])

    def test_mod_without_own_strategies_uses_general_route_and_hides_foreign_strategies(self) -> None:
        self.harness._mods_installed_cache["demo"]["general_scripts"] = []
        self.harness._routing_api_config = {
            "revision": 5,
            "global": {"strategy": {"kind": "zapret", "strategy_id": "base|general.bat"}, "manual": False},
            "rules": [
                {
                    "id": "service:mod:demo",
                    "service_id": "mod:demo",
                    "enabled": True,
                    "strategy": {
                        "kind": "zapret",
                        "strategy_id": "dota|Dota.bat",
                        "sections": [],
                    },
                }
            ],
            "service_modes": {
                "mod:demo": {
                    "mode": "own",
                    "strategy_id": "dota|Dota.bat",
                    "sections": [],
                }
            },
        }
        self.harness._routing_strategy_options.append(
            {
                "id": "dota|Dota.bat",
                "name": "Dota.bat",
                "bundle": "Dota 2",
                "bundle_id": "dota",
                "sections": ["tcp:443"],
                "available": True,
            }
        )
        self.assertEqual(self.harness._service_mode_for("mod:demo"), "general")
        dialog = self._open()
        self.assertEqual(
            [btn.text() for btn in dialog.findChildren(QPushButton) if btn.text() == "Own Route"],
            [],
        )
        general_btn = next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "General Route")
        self.assertTrue(general_btn.isChecked())
        combos = dialog.findChildren(QComboBox)
        self.assertFalse(any(combo.findData("dota|Dota.bat") >= 0 for combo in combos))
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        self.assertTrue(any("no own strategies" in text for text in labels))

    def _routing_unavailable_controls_are_disabled(self) -> None:
        self.harness.client = None
        dialog = self._open()
        save = dialog.findChild(QPushButton, "ModRoutingSaveButton")
        self.assertIsNotNone(save)
        self.assertFalse(save.isEnabled())
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        self.assertTrue(any("Routing API is unavailable" in text for text in labels))

    def test_mod_routing_lists_only_mod_strategies(self) -> None:
        for name in ("Dota.bat", "Dota (Alt).bat"):
            (self.mod_dir / name).write_text("@echo off\n", encoding="utf-8")
        self.harness._mods_installed_cache["demo"]["general_scripts"] = [
            "Dota.bat",
            "Dota (Alt).bat",
        ]
        self.harness._routing_api_config = {
            "revision": 5,
            "global": {"strategy": {"kind": "zapret", "strategy_id": "base|general.bat"}},
            "rules": [],
            "service_modes": {},
        }
        self.harness._routing_strategy_options.extend(
            [
                {
                    "id": "demo|Dota.bat",
                    "name": "Dota.bat",
                    "bundle_id": "demo",
                    "bundle": "Demo Mod",
                    "path": str(self.mod_dir / "Dota.bat"),
                    "sections": ["tcp:443"],
                    "available": True,
                },
                {
                    "id": "demo|Dota (Alt).bat",
                    "name": "Dota (Alt).bat",
                    "bundle_id": "demo",
                    "bundle": "Demo Mod",
                    "path": str(self.mod_dir / "Dota (Alt).bat"),
                    "sections": ["tcp:443", "udp:443"],
                    "available": True,
                },
            ]
        )
        self.harness._pending_mod_strategy_mods.clear()
        dialog = self._open()
        combos = dialog.findChildren(QComboBox)
        strategy_combo = next(
            (
                combo
                for combo in combos
                if combo.findData("demo|Dota.bat") >= 0
            ),
            None,
        )
        self.assertIsNotNone(strategy_combo)
        self.assertEqual(strategy_combo.findData("base|general.bat"), -1)
        self.assertIn(strategy_combo.currentData(), {"demo|Dota.bat", "demo|Dota (Alt).bat"})

    def test_many_strategy_sections_wrap_without_widening_the_dialog(self) -> None:
        from zapret_zen.ui.main_window import FlowLayout

        sections = [f"tcp:{443 + index}" for index in range(40)]
        (self.mod_dir / "Demo.bat").write_text("@echo off\n", encoding="utf-8")
        self.harness._mods_installed_cache["demo"]["general_scripts"] = ["Demo.bat"]
        self.harness._routing_strategy_options = [
            {
                "id": "demo|Demo.bat",
                "name": "Demo.bat",
                "bundle": "Demo Mod",
                "bundle_id": "demo",
                "path": str(self.mod_dir / "Demo.bat"),
                "sections": sections,
                "available": True,
            }
        ]
        self.harness._routing_api_config = {
            "revision": 5,
            "global": {"strategy": {"kind": "zapret", "strategy_id": "base|general.bat"}},
            "rules": [],
            "service_modes": {
                "mod:demo": {
                    "mode": "own",
                    "strategy_id": "demo|Demo.bat",
                    "sections": sections,
                }
            },
        }
        dialog = self._open()
        host = dialog.findChild(QWidget, "ModRoutingSections")
        self.assertIsNotNone(host)
        self.assertIsInstance(host.layout(), FlowLayout)
        boxes = [box for box in dialog.findChildren(QCheckBox) if box.text() in sections]
        self.assertEqual(len(boxes), 40)
        self.assertLess(host.sizeHint().width(), 700)
        self.assertGreater(host.heightForWidth(320), 40)
        self.assertLess(dialog.sizeHint().width(), 1500)

    def test_mod_strategy_selection_benchmarks_mod_targets_and_saves_route(self) -> None:
        for name in ("Dota.bat", "Dota (Alt).bat"):
            (self.mod_dir / name).write_text("@echo off\n", encoding="utf-8")
        (self.mod_dir / "lists" / "targets.txt").write_text("example.test\n", encoding="utf-8")
        self.harness._mods_installed_cache["demo"]["general_scripts"] = [
            "Dota.bat",
            "Dota (Alt).bat",
        ]
        self.harness._routing_api_config = {
            "revision": 5,
            "global": {"strategy": {"kind": "zapret", "strategy_id": "base|general.bat"}},
            "rules": [],
            "service_modes": {},
        }
        self.harness.client = _FakeClient()
        self.harness.client.next_config = {
            "revision": 6,
            "rules": [],
            "service_modes": {
                "mod:demo": {
                    "mode": "own",
                    "strategy_id": "demo|Dota (Alt).bat",
                    "sections": [],
                }
            },
        }
        self.harness._queue_mod_strategy_selection("demo")
        batch_calls = [
            call for call in self.harness.task_calls if call[0] == "run_general_diagnostic_batch"
        ]
        self.assertEqual(len(batch_calls), 1)
        action, payload, action_id = batch_calls[0]
        self.assertEqual(action_id, "__mod_strategy_benchmark__")
        general_ids = [entry["general_id"] for entry in payload["batch"]]
        self.assertEqual(general_ids, ["demo|Dota (Alt).bat", "demo|Dota.bat"])
        self.assertEqual(payload["targets"][0]["url"], "https://custom.example")

        self.harness._on_mod_strategy_benchmark_done(
            [
                {
                    "id": "demo|Dota.bat",
                    "name": "Dota.bat",
                    "status": "error",
                    "passed_targets": 0,
                    "total_targets": 1,
                },
                {
                    "id": "demo|Dota (Alt).bat",
                    "name": "Dota (Alt).bat",
                    "status": "ok",
                    "passed_targets": 1,
                    "total_targets": 1,
                },
            ]
        )
        self.assertEqual(len(self.harness.client.calls), 1)
        service_id, mode, strategy_id, sections, revision = self.harness.client.calls[0]
        self.assertEqual(service_id, "mod:demo")
        self.assertEqual(mode, "own")
        self.assertEqual(strategy_id, "demo|Dota (Alt).bat")
        self.assertEqual(sections, [])
        self.assertEqual(revision, 5)
        self.assertTrue(self.harness.applied_configs)

    def test_mod_strategy_selection_retries_after_revision_conflict(self) -> None:
        from zapret_zen.services.routing_api import ApiError

        (self.mod_dir / "Demo.bat").write_text("@echo off\n", encoding="utf-8")
        (self.mod_dir / "lists" / "targets.txt").write_text("example.test\n", encoding="utf-8")
        self.harness._mods_installed_cache["demo"]["general_scripts"] = ["Demo.bat"]
        self.harness._routing_api_config = {
            "revision": 5,
            "global": {"strategy": {"kind": "zapret", "strategy_id": "base|general.bat"}},
            "rules": [],
            "service_modes": {},
        }

        class _ConflictClient(_FakeClient):
            def __init__(self) -> None:
                super().__init__()
                self.conflicts = 1

            def set_service_mode(
                self,
                service_id,
                mode,
                *,
                strategy_id="",
                sections=None,
                expected_revision=None,
                on_done=None,
                on_error=None,
            ):
                self.calls.append(
                    (str(service_id), str(mode), str(strategy_id), list(sections or []), expected_revision)
                )
                if self.conflicts:
                    self.conflicts -= 1
                    if on_error is not None:
                        on_error(
                            ApiError(
                                "revision_conflict",
                                "routing configuration revision changed",
                                {"current_revision": 6},
                            )
                        )
                    return "call-conflict"
                if on_done is not None:
                    on_done({"state": {"config": copy.deepcopy(self.next_config)}})
                return "call-ok"

        client = _ConflictClient()
        client.next_config = {
            "revision": 7,
            "rules": [],
            "service_modes": {
                "mod:demo": {
                    "mode": "own",
                    "strategy_id": "demo|Demo.bat",
                    "sections": [],
                }
            },
        }
        self.harness.client = client
        self.harness._queue_mod_strategy_selection("demo")
        self.harness._on_mod_strategy_benchmark_done(
            [
                {
                    "id": "demo|Demo.bat",
                    "name": "Demo.bat",
                    "status": "ok",
                    "passed_targets": 1,
                    "total_targets": 1,
                }
            ]
        )
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0][4], 5)
        self.assertEqual(client.calls[1][4], 6)
        self.assertEqual(client.calls[1][2], "demo|Demo.bat")
        self.assertEqual(self.harness._routing_api_revision, 6)

    def test_apply_api_routing_config_mirrors_revision_without_bumping(self) -> None:
        class _MirrorSettings:
            def __init__(self) -> None:
                self.data = SimpleNamespace(
                    routing_rules=[{"id": "legacy", "hostlist": ["old.example"], "strategy_id": "old"}],
                    routing_revision=5,
                    selected_zapret_general="base|general.bat",
                    selected_service_ids=[],
                )

            def get(self):
                return self.data

            def update(self, **changes: object):
                if (
                    "routing_rules" in changes
                    and changes.get("routing_rules") != self.data.routing_rules
                    and "routing_revision" not in changes
                ):
                    self.data.routing_revision = int(self.data.routing_revision or 0) + 1
                for key, value in changes.items():
                    setattr(self.data, key, value)
                return self.data

        settings = _MirrorSettings()
        dummy = SimpleNamespace(
            context=SimpleNamespace(settings=settings),
            _update_routing_status=lambda: None,
            _refresh_routing_summary=lambda: None,
            _refresh_services_catalog_view=lambda: None,
        )
        config = {
            "revision": 6,
            "global": {"strategy": {"kind": "zapret", "strategy_id": "base|general.bat"}, "manual": False},
            "rules": [],
            "service_modes": {},
            "selected_service_ids": [],
        }
        MainWindow._apply_api_routing_config(dummy, config)
        self.assertEqual(dummy._routing_api_revision, 6)
        self.assertEqual(settings.data.routing_revision, 6)
        self.assertEqual(settings.data.routing_rules, [])

    def test_unavailable_mod_details_disable_configuration(self) -> None:
        self.harness._mods_installed_cache.clear()
        self.harness._mods_index_cache = [
            {
                "id": "future",
                "name": "Future Mod",
                "description": "Requires newer app",
                "category": "gaming",
                "core": "zapret2",
                "min_app_version": "99.0.0",
            }
        ]
        dialog = self._open("future")
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        self.assertTrue(any("99.0.0" in text for text in labels))
        install = dialog.findChild(QPushButton, "ModDetailsInstallButton")
        self.assertIsNotNone(install)
        self.assertFalse(install.isEnabled())
        domains_save = dialog.findChild(QPushButton, "ModDomainsSaveButton")
        self.assertIsNotNone(domains_save)
        self.assertFalse(domains_save.isEnabled())

    def test_refresh_mods_populates_view_and_persists_loading_state(self) -> None:
        widget = ModsCatalogWidget(translator=lambda ru, en="": en or ru)
        self.harness._mods_catalog_view = widget
        self.harness._mods_catalog_loading = True
        self.harness._mods_installed_cache.clear()
        self.harness._mods_index_cache.clear()
        self.harness.refresh_mods()
        self.assertIsNotNone(widget.findChild(QWidget, "ModsLoadingSection"))
        payload = {
            "index": [
                {"id": "canva", "name": "Canva Fix", "category": "workplace", "core": "zapret2"}
            ],
            "installed": [
                {
                    "id": "canva",
                    "name": "Canva Fix",
                    "path": str(self.mod_dir),
                    "enabled": True,
                }
            ],
        }
        self.harness.refresh_mods(payload)
        row = widget.row_for("canva")
        self.assertIsNotNone(row)
        self.assertEqual(row._status_label.text(), "ENABLED")
        self.assertEqual(self.harness._mods_installed_cache["canva"]["enabled"], True)


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class ModsDesignTests(unittest.TestCase):
    def test_stylesheet_uses_mono_statuses_and_theme_states(self) -> None:
        css = build_stylesheet("dark", accent="#3b82f6")
        self.assertIn('QLabel[class="modStatus"]', css)
        self.assertIn('font-family: "JetBrains Mono"', css)
        self.assertIn('QLabel[class="modStatus"][state="enabled"]', css)
        self.assertIn('QLabel[class="modStatus"][state="disabled"]', css)
        self.assertIn('QLabel[class="modStatus"][state="error"]', css)
        self.assertIn('QToolButton[class="modToggle"]', css)
        self.assertIn("QPlainTextEdit#ModDomainsInput", css)
        light = build_stylesheet("light", accent="#22c55e")
        self.assertNotEqual(css, light)
        self.assertIn("#22c55e", light)
        tokens = resolve_design_tokens("light", "#22c55e")
        self.assertEqual(tokens.accent, "#22c55e")

    def test_icon_frame_and_spinner_use_png_and_svg_assets(self) -> None:
        tokens = resolve_design_tokens("dark", "#bfc3c9")
        frame = ModIconFrame(42)
        frame.set_tokens(tokens)
        frame.set_state("enabled")
        frame.set_icon_path(str(ROOT / "ui_assets" / "service_icons" / "mods.png"))
        self.assertFalse(frame._pixmap.isNull())
        frame.set_icon_path(str(ROOT / "ui_assets" / "icons" / "mod.svg"))
        self.assertFalse(frame._pixmap.isNull())
        self.assertIn("<svg", (ROOT / "ui_assets" / "icons" / "mod.svg").read_text(encoding="utf-8"))
        self.assertIn("<svg", (ROOT / "ui_assets" / "icons" / "mods.svg").read_text(encoding="utf-8"))
        frame.set_state("disabled")
        self.assertFalse(frame._pixmap.isNull())
        spinner = ModStatusSpinner()
        spinner.set_accent_color("#3b82f6")
        spinner.set_running(True)
        self.assertTrue(spinner.isRunning())
        self.assertTrue(Path(spinner.svg_path()).is_file())
        self.assertFalse(spinner._tinted.isNull())
        spinner.set_running(False)
        self.assertFalse(spinner.isRunning())


if __name__ == "__main__":
    unittest.main()
