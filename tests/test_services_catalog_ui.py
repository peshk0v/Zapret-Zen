"""Stage 2: Services catalog, PNG icons, details and routing summary tests."""

from __future__ import annotations

import json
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
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent, QPixmap
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QDialog,
        QLabel,
        QPushButton,
        QToolButton,
        QVBoxLayout,
        QWidget,
    )
except Exception as error:  # pragma: no cover - depends on environment
    QT_ERROR = error
else:
    try:
        from zapret_zen.services.service_catalog import SERVICE_PRESETS, ServicePreset
        from zapret_zen.ui import main_window as main_window_module
        from zapret_zen.ui import services_view as services_view_module
        from zapret_zen.ui.main_window import MainWindow, _RoutingSettingsMixin
        from zapret_zen.ui.services_view import (
            ServiceCatalogCategory,
            ServiceCatalogEntry,
            ServicesCatalogWidget,
            availability_state,
            route_state,
        )
        from zapret_zen.ui.theme import resolve_design_tokens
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


class _Client:
    available = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def supports(self, method: str | None = None) -> bool:
        return True

    def set_service_mode(self, service_id, mode, *, strategy_id="", sections=None, expected_revision=None, on_done=None, on_error=None):
        payload = {
            "service_id": service_id,
            "mode": mode,
            "strategy_id": strategy_id,
            "sections": list(sections or []),
            "expected_revision": expected_revision,
        }
        self.calls.append(("routing.set_service_mode", payload))
        if on_done is not None:
            on_done({"state": {"config": {"revision": (expected_revision or 0) + 1, "rules": [], "service_modes": {}}}})
        return "call-1"


class _CatalogHarness:
    """Minimal host for MainWindow catalog helpers (no full window needed)."""

    _all_service_presets = MainWindow._all_service_presets
    _all_service_categories = MainWindow._all_service_categories
    _service_catalog_record = MainWindow._service_catalog_record
    _service_always_apply = MainWindow._service_always_apply
    _service_is_supported = MainWindow._service_is_supported
    _service_mode_for = MainWindow._service_mode_for
    _service_domains = MainWindow._service_domains
    _service_test_targets = MainWindow._service_test_targets
    _service_card_texts = MainWindow._service_card_texts
    _service_title_by_id = MainWindow._service_title_by_id
    _service_route_meta = MainWindow._service_route_meta
    _service_catalog_entry = MainWindow._service_catalog_entry
    _services_catalog_data = MainWindow._services_catalog_data
    _service_availability = MainWindow._service_availability
    _service_availability_state = MainWindow._service_availability_state
    _service_availability_text = MainWindow._service_availability_text
    _service_last_check_text = MainWindow._service_last_check_text
    _set_service_favorite = MainWindow._set_service_favorite
    _refresh_dashboard_favorites = lambda self: None
    _refresh_services_catalog_view = lambda self: None
    _mod_id_from_service = staticmethod(MainWindow._mod_id_from_service)
    _mod_installed_entry = lambda self, mod_id: None

    def __init__(self, **settings_kwargs: object) -> None:
        self.context = SimpleNamespace(settings=_Settings(**settings_kwargs))
        self._catalog_services: list[dict] = []
        self._catalog_presets: dict[str, ServicePreset] = {}
        self._routing_api_config: dict = {"rules": [], "service_modes": {}}
        self._routing_strategy_options: list[dict] = []
        self._service_availability_cache: dict[str, dict] = {}
        self._service_checking_ids: set[str] = set()

    def _t(self, ru: str, en: str = "") -> str:
        return en or ru

    def _format_check_timestamp(self, value) -> str:
        return "12:34:56" if value else ""

    def _selected_service_ids(self) -> list[str]:
        return list(self.context.settings.get().selected_service_ids)

    def _routing_default_strategy(self) -> str:
        return "base|general.bat"


class _DetailsHarness(_CatalogHarness):
    _show_service_details = MainWindow._show_service_details
    _set_label_state = MainWindow._set_label_state
    _service_check_params = MainWindow._service_check_params
    _service_effective_strategy = MainWindow._service_effective_strategy
    _set_service_availability = MainWindow._set_service_availability
    _get_routing_api = lambda self: self.client

    def __init__(self, *, api_available: bool = True) -> None:
        super().__init__(selected_service_ids=["discord"])
        self.client = _Client() if api_available else None
        self.applied_configs: list[dict] = []
        self.refreshed = 0
        self.toggled: list[tuple[str, bool]] = []
        self._routing_api_revision = 5
        self._routing_strategy_options = [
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
                "available": False,
            },
        ]
        discord = next(p for p in SERVICE_PRESETS if p.id == "discord")
        self._presets = [discord]

    def _all_service_presets(self) -> list[ServicePreset]:
        return list(self._presets)

    def _apply_api_routing_config(self, config) -> None:
        self.applied_configs.append(dict(config))
        self._routing_api_config = dict(config)

    def _refresh_dashboard_favorites(self) -> None:
        self.refreshed += 1

    def _refresh_services_catalog_view(self) -> None:
        self.refreshed += 1

    def _on_service_card_toggled(self, service_id: str, selected: bool) -> None:
        self.toggled.append((service_id, bool(selected)))
        current = set(self.context.settings.get().selected_service_ids)
        if selected:
            current.add(service_id)
        else:
            current.discard(service_id)
        self.context.settings.update(selected_service_ids=sorted(current))

    def start_routing_check_via_api(self, params=None, *, on_progress=None, on_done=None, on_error=None, on_cancelled=None):
        self.last_check_params = dict(params or {})
        if on_done is not None:
            on_done(
                {
                    "status": "ok",
                    "passed_targets": 2,
                    "total_targets": 2,
                    "failed_targets": [],
                    "checked_at_unix_ms": 1000,
                }
            )
        return "op-1"


class _FakeDialog(QDialog):
    instances: list["_FakeDialog"] = []

    def __init__(self, parent, context, title: str) -> None:
        super().__init__()
        self.title = title
        self.body_layout = QVBoxLayout(self)
        self.setObjectName("FakeServiceDetails")
        _FakeDialog.instances.append(self)

    def exec(self) -> int:
        return 0

    def accept(self) -> None:
        pass


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class ServicesCatalogWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_status_helpers_distinguish_real_states(self) -> None:
        self.assertEqual(availability_state(None), "unknown")
        self.assertEqual(availability_state({"passed_targets": 2, "total_targets": 2}), "available")
        self.assertEqual(availability_state({"passed_targets": 1, "total_targets": 2}), "unavailable")
        self.assertEqual(availability_state({"status": "error", "error": "timeout"}), "error")
        self.assertEqual(availability_state(None, checking=True), "checking")
        self.assertEqual(route_state(mode="own", enabled=True, own_route_enabled=True, own_strategy_id="s"), "active")
        self.assertEqual(route_state(mode="own", enabled=True, own_route_enabled=False, own_strategy_id="s"), "inactive")
        self.assertEqual(route_state(mode="own", enabled=True, own_route_enabled=True, own_strategy_id=""), "error")
        self.assertEqual(route_state(mode="general", enabled=True, global_strategy_id="g"), "active")
        self.assertEqual(route_state(mode="auto", enabled=False), "inactive")

    def test_widget_sections_favorites_statuses_and_theme_adaptation(self) -> None:
        widget = ServicesCatalogWidget()
        dark = resolve_design_tokens("dark", "#3b82f6")
        widget.set_tokens(dark)
        discord = ServiceCatalogEntry(
            id="discord", name="Discord", description="Voice", category_id="socials",
            enabled=True, favorite=True, mode="own", route_active=True, route_state="active",
            availability="available", availability_text="available 2/2",
        )
        youtube = ServiceCatalogEntry(
            id="youtube", name="YouTube", description="Video", category_id="media",
            enabled=False, favorite=False, mode="auto", route_state="inactive",
            availability="unavailable",
        )
        widget.set_data(
            [discord],
            [
                ServiceCatalogCategory("socials", "Social", "Chat", (discord,)),
                ServiceCatalogCategory("media", "Media", "Video", (youtube,)),
            ],
        )
        self.assertIsNotNone(widget.section_for("ServicesFavoritesSection"))
        self.assertIsNotNone(widget.section_for("ServicesCategory_socials"))
        self.assertIsNotNone(widget.section_for("ServicesCategory_media"))
        discord_tile = widget.tile_for("discord")
        youtube_tile = widget.tile_for("youtube")
        self.assertIsNotNone(discord_tile)
        self.assertIsNotNone(youtube_tile)
        self.assertEqual(discord_tile._availability_chip.text(), "Available")
        self.assertEqual(youtube_tile._availability_chip.text(), "Unavailable")
        self.assertTrue(hasattr(discord_tile, "_icon_frame"))
        self.assertFalse(hasattr(discord_tile, "_state_chip"))
        self.assertFalse(hasattr(discord_tile, "_route_chip"))
        self.assertFalse(hasattr(discord_tile, "_mode_chip"))
        self.assertFalse(hasattr(discord_tile, "_pin_btn"))
        self.assertEqual(discord_tile._icon_frame._tokens.accent, "#3b82f6")
        self.assertTrue(discord_tile._toggle_btn.isChecked())
        self.assertEqual(discord_tile._toggle_btn.text(), "ON")
        self.assertEqual(discord_tile._tokens.accent, "#3b82f6")
        light = resolve_design_tokens("light", "#22c55e")
        widget.set_tokens(light)
        self.assertEqual(widget.tile_for("discord")._tokens.accent, "#22c55e")
        self.assertEqual(widget.tile_for("discord")._tokens.is_light, True)
        self.assertEqual(widget.tile_for("discord")._icon_frame._tokens.accent, "#22c55e")
        self.assertEqual(widget.tile_for("discord")._icon_frame._tokens.is_light, True)
        # In-place updates keep the same tile and update its status.
        updated = ServiceCatalogEntry(
            id="discord", name="Discord", description="Voice", category_id="socials",
            enabled=False, favorite=True, mode="auto", route_state="error", route_active=False,
            availability="error", error="timeout",
        )
        widget.set_data(
            [updated],
            [
                ServiceCatalogCategory("socials", "Social", "Chat", (updated,)),
                ServiceCatalogCategory("media", "Media", "Video", (youtube,)),
            ],
        )
        self.assertIs(widget.tile_for("discord"), discord_tile)
        self.assertFalse(discord_tile._toggle_btn.isChecked())
        self.assertEqual(discord_tile._toggle_btn.text(), "OFF")
        self.assertEqual(discord_tile._availability_chip.text(), "Error")

    def test_tile_controls_emit_real_actions(self) -> None:
        widget = ServicesCatalogWidget()
        entry = ServiceCatalogEntry(
            id="discord", name="Discord", description="Voice", category_id="socials",
            enabled=False, favorite=False, availability="unknown",
        )
        widget.set_data([], [ServiceCatalogCategory("socials", "Social", "", (entry,))])
        tile = widget.tile_for("discord")
        self.assertIsNotNone(tile)
        selection_events: list[tuple[str, bool]] = []
        details_events: list[str] = []
        widget.selection_toggled.connect(lambda sid, val: selection_events.append((sid, val)))
        widget.details_requested.connect(lambda sid: details_events.append(sid))
        tile._toggle_btn.click()
        self.assertEqual(selection_events, [("discord", True)])
        QTest.mouseClick(tile, Qt.MouseButton.LeftButton)
        self.assertEqual(details_events, ["discord"])

    def test_service_cards_are_square_with_compact_icon_and_core_content(self) -> None:
        widget = ServicesCatalogWidget()
        entries = [
            ServiceCatalogEntry(
                id=f"service-{index}",
                name=f"Service {index}",
                description="Short description",
                category_id="socials",
                enabled=index % 2 == 0,
                favorite=True,
                availability="available" if index % 2 == 0 else "unavailable",
            )
            for index in range(8)
        ]
        widget.set_data(
            [],
            [ServiceCatalogCategory("socials", "Social", "", tuple(entries))],
        )
        tile = widget.tile_for("service-0")
        self.assertIsNotNone(tile)
        self.assertTrue(hasattr(tile, "_icon_frame"))
        self.assertLess(tile.height(), tile.width())
        self.assertGreaterEqual(tile.height(), int(tile.width() * 0.78))
        self.assertLessEqual(tile.height(), int(tile.width() * 0.86))
        self.assertGreaterEqual(tile.width(), 150)
        for removed in ("_pin_btn", "_mode_chip", "_state_chip", "_route_chip"):
            self.assertFalse(hasattr(tile, removed))
        self.assertTrue(tile._name_label.full_text().startswith("Service"))
        self.assertEqual(tile._desc_label.full_text(), "Short description")
        self.assertEqual(tile._availability_chip.text(), "Available")
        self.assertEqual(tile._toggle_btn.text(), "ON")

    def test_long_description_is_single_line_with_full_text_in_tooltip(self) -> None:
        widget = ServicesCatalogWidget()
        long_description = (
            "Очень длинное описание сервиса, которое не должно переноситься "
            "на несколько строк внутри компактной карточки"
        )
        entry = ServiceCatalogEntry(
            id="long-desc",
            name="Long description service",
            description=long_description,
            category_id="socials",
        )
        widget.set_data([], [ServiceCatalogCategory("socials", "Social", "", (entry,))])
        tile = widget.tile_for("long-desc")
        self.assertIsNotNone(tile)
        self.assertFalse(tile._desc_label.wordWrap())
        self.assertEqual(tile._desc_label.full_text(), long_description)
        self.assertEqual(tile._desc_label.toolTip(), long_description)
        tile._desc_label.resize(80, 18)
        tile._desc_label._refresh_elision()
        self.assertLessEqual(
            tile._desc_label.fontMetrics().horizontalAdvance(tile._desc_label.text()),
            80,
        )
        self.assertNotEqual(tile._desc_label.text(), long_description)

    def test_adaptive_grid_adds_columns_when_width_grows(self) -> None:
        widget = ServicesCatalogWidget()
        entries = [
            ServiceCatalogEntry(
                id=f"service-{index}",
                name=f"Service {index}",
                description="Description",
                category_id="socials",
            )
            for index in range(12)
        ]
        widget.set_data(
            [],
            [ServiceCatalogCategory("socials", "Social", "", tuple(entries))],
        )
        grid = widget.findChild(QWidget, "ServicesCategory_socials_Grid")
        self.assertIsNotNone(grid)
        grid.resize(360, 600)
        grid._relayout(force=True)
        narrow_columns = grid.column_count()
        narrow_side = grid.tile_side()
        self.assertEqual(grid.tiles()[0].width(), narrow_side)
        self.assertLess(grid.tiles()[0].height(), grid.tiles()[0].width())
        grid.resize(900, 600)
        grid._relayout(force=True)
        wide_columns = grid.column_count()
        wide_side = grid.tile_side()
        self.assertGreater(wide_columns, narrow_columns)
        self.assertGreater(narrow_columns, 1)
        self.assertEqual(grid.tiles()[0].width(), wide_side)
        self.assertLess(grid.tiles()[0].height(), grid.tiles()[0].width())

    def test_live_filter_searches_all_sections_and_restores_catalog(self) -> None:
        widget = ServicesCatalogWidget()
        entries = [
            ServiceCatalogEntry(id="discord", name="Discord", description="Voice chat", category_id="socials", favorite=True),
            ServiceCatalogEntry(id="youtube", name="YouTube", description="Video hosting", category_id="media", search_text="видео"),
            ServiceCatalogEntry(id="github", name="GitHub", description="Code hosting", category_id="dev"),
        ]
        widget.set_data(
            [entries[0]],
            [
                ServiceCatalogCategory("socials", "Social", "Chat", (entries[0],)),
                ServiceCatalogCategory("media", "Media", "Video", (entries[1],)),
                ServiceCatalogCategory("dev", "Dev", "Code", (entries[2],)),
            ],
        )
        socials = widget.section_for("ServicesCategory_socials")
        media = widget.section_for("ServicesCategory_media")
        dev = widget.section_for("ServicesCategory_dev")
        favorites = widget.section_for("ServicesFavoritesSection")
        self.assertTrue(all(section is not None for section in (socials, media, dev, favorites)))
        widget.set_filter("you")
        self.assertFalse(media.isHidden())
        self.assertTrue(socials.isHidden())
        self.assertTrue(dev.isHidden())
        self.assertTrue(favorites.isHidden())
        self.assertIsNotNone(widget.tile_for("youtube").parent())
        self.assertIsNone(widget.tile_for("discord").parent())
        # Russian search text from the preset aliases also matches.
        widget.set_filter("видео")
        self.assertFalse(media.isHidden())
        self.assertTrue(socials.isHidden())
        # No matches show an explicit empty state and hide every section.
        widget.set_filter("no-such-service")
        self.assertTrue(socials.isHidden() and media.isHidden() and dev.isHidden())
        empty_label = widget.findChild(QLabel, "ServicesEmptySearchLabel")
        self.assertIsNotNone(empty_label)
        self.assertFalse(empty_label.isHidden())
        widget.set_filter("")
        self.assertFalse(socials.isHidden())
        self.assertFalse(media.isHidden())
        self.assertFalse(dev.isHidden())
        self.assertIsNotNone(widget.tile_for("discord").parent())
        self.assertTrue(empty_label.isHidden())
        self.assertEqual(widget.filter_text(), "")


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class ServicesCatalogDataTests(unittest.TestCase):
    def _harness(self) -> _CatalogHarness:
        harness = _CatalogHarness(
            selected_service_ids=["discord"],
            favorite_service_ids=["discord", "ghost"],
        )
        harness._catalog_services = [
            {
                "id": "discord",
                "name": "Discord",
                "group": "socials",
                "icon": "discord.svg",
                "parts": [
                    {
                        "domains": ["discord.com"],
                        "ips": [],
                        "test_targets": [{"name": "Discord", "url": "https://discord.com"}],
                    }
                ],
            },
            {
                "id": "ghost",
                "name": "Ghost",
                "group": "socials",
                "icon": "ghost.svg",
                "parts": [],
            },
        ]
        harness._catalog_presets = {
            "ghost": ServicePreset("ghost", "Ghost", "Ghost", "", "", "ghost.png", "#000000")
        }
        harness._routing_api_config = {
            "global": {"strategy": {"kind": "zapret", "strategy_id": "base|general.bat"}, "manual": False},
            "rules": [],
            "service_modes": {},
        }
        return harness

    def test_unsupported_services_are_hidden_and_legacy_ids_are_omitted(self) -> None:
        harness = self._harness()
        categories = {cat.id: cat for cat in harness._all_service_categories()}
        # Hardcoded category members without a bundled preset/catalog entry
        # (for example Signal) are not turned into fake cards.
        self.assertIn("signal", list(categories["socials"].member_ids))
        self.assertFalse(harness._service_is_supported("ghost", harness._catalog_presets["ghost"]))
        _, data_categories = harness._services_catalog_data()
        all_ids = [entry.id for cat in data_categories for entry in cat.entries]
        self.assertNotIn("signal", all_ids)
        self.assertNotIn("ghost", all_ids)
        self.assertIn("discord", all_ids)

    def test_catalog_data_separates_favorites_and_tracks_modes_and_availability(self) -> None:
        harness = self._harness()
        harness._routing_api_config = {
            "global": {"strategy": {"kind": "zapret", "strategy_id": "base|general.bat"}, "manual": True},
            "rules": [
                {
                    "id": "service:discord",
                    "service_id": "discord",
                    "enabled": True,
                    "strategy": {"kind": "zapret", "strategy_id": "netzapret|Universal.bat", "sections": ["tcp:443"]},
                }
            ],
            "service_modes": {
                "discord": {"mode": "own", "strategy_id": "netzapret|Universal.bat", "sections": ["tcp:443"]},
                "youtube": {"mode": "general", "strategy_id": "", "sections": []},
            },
        }
        harness._service_availability_cache = {
            "discord": {"status": "ok", "passed_targets": 2, "total_targets": 2, "checked_at": 1234},
            "github": {"status": "error", "error": "timeout"},
        }
        harness._service_checking_ids = {"reddit"}
        favorites, categories = harness._services_catalog_data()
        self.assertEqual([entry.id for entry in favorites], ["discord"])
        entries = {entry.id: entry for cat in categories for entry in cat.entries}
        discord = entries["discord"]
        self.assertEqual(discord.mode, "own")
        self.assertEqual(discord.strategy_id, "netzapret|Universal.bat")
        self.assertEqual(discord.route_state, "active")
        self.assertEqual(discord.availability, "available")
        self.assertIn("2/2", discord.availability_text)
        self.assertEqual(discord.last_check, "12:34:56")
        self.assertEqual(entries["youtube"].mode, "general")
        self.assertEqual(entries["github"].availability, "error")
        self.assertEqual(entries["reddit"].availability, "checking")
        self.assertEqual(entries["reddit"].route_state, "checking")

    def test_pinning_persists_via_settings_update(self) -> None:
        harness = self._harness()
        harness._set_service_favorite("discord", False)
        self.assertEqual(harness.context.settings.get().favorite_service_ids, ["ghost"])
        self.assertIn("favorite_service_ids", harness.context.settings.updates[-1])
        harness._set_service_favorite("youtube", True)
        self.assertEqual(harness.context.settings.get().favorite_service_ids, ["ghost", "youtube"])


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class ServiceDetailsTests(unittest.TestCase):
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

    def tearDown(self) -> None:
        main_window_module.AppDialog = self._original_dialog

    def _open(self, harness: _DetailsHarness) -> _FakeDialog:
        MainWindow._show_service_details(harness, "discord")
        self.assertTrue(_FakeDialog.instances)
        return _FakeDialog.instances[-1]

    def test_details_show_real_state_and_save_calls_routing_api(self) -> None:
        harness = _DetailsHarness(api_available=True)
        harness._service_availability_cache = {
            "discord": {"status": "ok", "passed_targets": 2, "total_targets": 2, "checked_at": 42}
        }
        dialog = self._open(harness)
        labels = {label.text() for label in dialog.findChildren(QLabel)}
        self.assertTrue(any("Discord" in text for text in labels))
        self.assertTrue(any("Available" in text for text in labels))
        self.assertTrue(any("Auto (automatic)" in text for text in labels))
        self.assertTrue(any("ROUTE ACTIVE" in text or "ROUTE INACTIVE" in text for text in labels))
        self.assertTrue(any("12:34:56" in text for text in labels))
        save = next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "Save")
        save.click()
        self.assertEqual(len(harness.client.calls), 1)
        method, payload = harness.client.calls[0]
        self.assertEqual(method, "routing.set_service_mode")
        self.assertEqual(payload["service_id"], "discord")
        self.assertEqual(payload["mode"], "auto")
        self.assertEqual(payload["expected_revision"], 5)
        self.assertTrue(harness.applied_configs)
        self.assertGreaterEqual(harness.refreshed, 1)

    def test_details_truncate_long_domain_lists_and_have_no_service_icon(self) -> None:
        harness = _DetailsHarness(api_available=True)
        harness._catalog_services = [
            {
                "id": "discord",
                "name": "Discord",
                "parts": [
                    {
                        "domains": [f"domain{i}.discord.test" for i in range(9)],
                        "test_targets": [{"name": "Discord", "url": "https://discord.com"}],
                    }
                ],
            }
        ]
        dialog = self._open(harness)
        texts = [label.text() for label in dialog.findChildren(QLabel)]
        domains_text = next((text for text in texts if text.startswith("Domains:")), "")
        self.assertTrue(domains_text)
        self.assertIn("domain0.discord.test", domains_text)
        self.assertIn("domain4.discord.test", domains_text)
        self.assertNotIn("domain5.discord.test", domains_text)
        self.assertIn("and 4 more", domains_text)
        self.assertFalse(any("Icon" in type(widget).__name__ for widget in dialog.findChildren(QToolButton)))

    def test_own_route_sends_strategy_and_sections(self) -> None:
        harness = _DetailsHarness(api_available=True)
        dialog = self._open(harness)
        own_btn = next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "Own Route")
        own_btn.click()
        # Find the strategy combo via the routing section.
        from PySide6.QtWidgets import QComboBox
        combos = dialog.findChildren(QComboBox)
        self.assertTrue(combos)
        strategy_combo = combos[0]
        self.assertTrue(strategy_combo.isEnabled())
        sections = [box.text() for box in dialog.findChildren(QCheckBox) if box.text() in {"tcp:443", "udp:443"}]
        self.assertEqual(set(sections), {"tcp:443", "udp:443"})
        save = next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "Save")
        save.click()
        self.assertEqual(len(harness.client.calls), 1)
        payload = harness.client.calls[0][1]
        self.assertEqual(payload["mode"], "own")
        self.assertEqual(payload["strategy_id"], "base|general.bat")
        self.assertEqual(set(payload["sections"]), {"tcp:443", "udp:443"})

    def test_unavailable_api_disables_controls_instead_of_faking_them(self) -> None:
        harness = _DetailsHarness(api_available=False)
        dialog = self._open(harness)
        mode_buttons = [
            btn for btn in dialog.findChildren(QPushButton)
            if btn.text() in {"Auto", "General Route", "Own Route"}
        ]
        self.assertTrue(mode_buttons)
        self.assertTrue(all(not btn.isEnabled() for btn in mode_buttons))
        save = next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "Save")
        check = next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "Check availability")
        self.assertFalse(save.isEnabled())
        self.assertFalse(check.isEnabled())
        labels = {label.text() for label in dialog.findChildren(QLabel)}
        self.assertIn("Routing API is unavailable", labels)

    def test_availability_check_updates_real_state(self) -> None:
        harness = _DetailsHarness(api_available=True)
        dialog = self._open(harness)
        check = next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "Check availability")
        check.click()
        self.assertIn("discord", harness._service_availability_cache)
        self.assertEqual(harness._service_availability_cache["discord"]["passed_targets"], 2)
        self.assertEqual(harness._service_availability_cache["discord"]["total_targets"], 2)
        self.assertEqual(harness._service_checking_ids, set())
        self.assertGreaterEqual(harness.refreshed, 1)

    def test_split_label_favorite_persists(self) -> None:
        harness = _DetailsHarness(api_available=True)
        dialog = self._open(harness)
        pin = next(
            btn for btn in dialog.findChildren(QToolButton)
            if btn.property("class") == "servicePin"
        )
        pin.click()
        self.assertEqual(harness.context.settings.get().favorite_service_ids, ["discord"])
        pin.click()
        self.assertEqual(harness.context.settings.get().favorite_service_ids, [])


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class RoutingSummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_routing_page_summary_distinguishes_manual_and_automatic_routes(self) -> None:
        class _Settings:
            def __init__(self):
                self.data = SimpleNamespace(
                    routing_rules=[],
                    selected_zapret_general="base|general.bat",
                    routing_settings={"auto_apply": True, "periodic_optimization_enabled": True, "schedule": {"run_on_startup": True, "periodic_enabled": True, "interval_minutes": 60}},
                )
            def get(self):
                return self.data
            def update(self, **changes):
                for key, value in changes.items():
                    setattr(self.data, key, value)
                return self.data

        class _Harness(_RoutingSettingsMixin):
            def __init__(self):
                self.context = SimpleNamespace(settings=_Settings(), processes=None)
                self._routing_sections = {}
                self._routing_loading = False
                self._routing_api = None
                self._general_options_cache = []
            def _t(self, ru: str, en: str = "") -> str:
                return en or ru
            def _show_service_details(self, service_id: str) -> None:
                self.opened = service_id

        harness = _Harness()
        page, _ = harness._build_routing_settings_page()
        self.assertIsNotNone(page)
        harness._apply_api_routing_config(
            {
                "revision": 3,
                "global": {"strategy": {"kind": "zapret", "strategy_id": "base|general.bat"}, "manual": True},
                "rules": [
                    {"id": "yt", "enabled": True, "hostlist": ["youtube.com"], "source": "user", "strategy": {"kind": "zapret", "strategy_id": "base|general.bat", "sections": []}},
                    {"id": "smart-1", "enabled": True, "hostlist": ["example.com"], "source": "smart", "strategy": {"kind": "zapret", "strategy_id": "base|general.bat", "sections": []}},
                ],
                "service_modes": {
                    "discord": {"mode": "own", "strategy_id": "base|general.bat", "sections": []},
                    "youtube": {"mode": "general", "strategy_id": "", "sections": []},
                },
            }
        )
        self.assertIn("General route: base|general.bat", harness._routing_mode_summary.text())
        self.assertIn("manual", harness._routing_mode_summary.text().lower())
        routes_text = harness._routing_routes_summary.text()
        self.assertIn("active 2", routes_text)
        self.assertIn("manual 1", routes_text)
        self.assertIn("automatic 1", routes_text)
        texts = [label.text() for label in harness._routing_service_modes_host.findChildren(QLabel)]
        self.assertIn("OWN ROUTE", texts)
        self.assertIn("GENERAL ROUTE", texts)
        buttons = harness._routing_service_modes_host.findChildren(QPushButton)
        self.assertTrue(buttons)
        buttons[0].click()
        self.assertTrue(hasattr(harness, "opened"))


@unittest.skipIf(QT_ERROR is not None, f"Qt UI is unavailable: {QT_ERROR}")
class DialogAndOnboardingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
        elif not isinstance(app, QApplication):
            raise unittest.SkipTest("a QCoreApplication already owns this process")
        cls.app = app

    def test_dialog_close_button_has_no_offcentre_padding(self) -> None:
        from zapret_zen.ui.theme import build_stylesheet
        css = build_stylesheet("dark", accent="#bfc3c9")
        self.assertIn('QToolButton[class="window"][role="close"]', css)
        self.assertNotIn("padding: 0px 1px 1px 0px;", css)
        self.assertNotIn("padding: 0px 1px 2px 0px;", css)
        self.assertIn("border-radius: 12px;", css)
        self.assertIn("font-size: 20pt;", css)

    def test_onboarding_service_toggle_has_no_icon_and_uses_localized_name(self) -> None:
        from zapret_zen.services.service_catalog import ServiceCategory
        from zapret_zen.ui.main_window import ServiceCategoryCard, ServiceToggleCard
        preset = next(p for p in SERVICE_PRESETS if p.id == "discord")
        toggle = ServiceToggleCard(preset, "Discord")
        self.assertFalse(hasattr(toggle, "_icon_label"))
        self.assertEqual(toggle.height(), 36)
        toggle.set_display_name("Discord RU")
        self.assertEqual(toggle._name_label.text(), "Discord RU")
        category = ServiceCategory(
            "socials", "Соцсети", "Social", "Описание", "Description", "socials.svg", ("discord",)
        )
        card = ServiceCategoryCard(category)
        card.set_texts("Соцсети", "Описание")
        card.set_service_toggles([preset], None, set(), {"discord": "Discord RU"})
        self.assertEqual(card._services_grid.count(), 1)
        toggle_in_card = card._services_grid.itemAt(0).widget()
        self.assertIsInstance(toggle_in_card, ServiceToggleCard)
        self.assertEqual(toggle_in_card._name_label.text(), "Discord RU")
        self.assertFalse(hasattr(toggle_in_card, "_icon_label"))


if __name__ == "__main__":
    unittest.main()
