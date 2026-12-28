"""Services catalog helpers: dynamic categories, routing mode lookup, domains."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

try:
    from zapret_zen.ui.main_window import MainWindow
except Exception as error:  # pragma: no cover - missing app dependencies
    MainWindow = None
    _IMPORT_ERROR = error
else:
    _IMPORT_ERROR = None


@unittest.skipIf(MainWindow is None, f"UI import failed: {_IMPORT_ERROR}")
class ServiceCatalogHelperTests(unittest.TestCase):
    def _harness(self, catalog: list[dict] | None = None):
        harness = object.__new__(MainWindow) if False else _Harness()
        harness._catalog_services = list(catalog or [])
        harness._catalog_presets = {}
        return harness

    def test_catalog_groups_extend_categories_and_add_new_ones(self) -> None:
        harness = self._harness(
            [
                {"id": "discord", "name": "Discord", "group": "socials"},
                {"id": "platform-one", "name": "Platform One", "group": "platform"},
            ]
        )
        categories = {cat.id: cat for cat in harness._all_service_categories()}
        self.assertIn("platform", categories)
        self.assertIn("platform-one", categories["platform"].member_ids)
        self.assertIn("discord", categories["socials"].member_ids)

    def test_service_mode_is_derived_from_config_and_routes(self) -> None:
        harness = self._harness()
        harness._routing_api_config = {
            "service_modes": {"discord": {"mode": "general"}},
            "rules": [{"service_id": "youtube", "id": "service:youtube"}],
        }
        self.assertEqual(harness._service_mode_for("discord"), "general")
        self.assertEqual(harness._service_mode_for("youtube"), "own")
        self.assertEqual(harness._service_mode_for("github"), "auto")

    def test_mod_services_do_not_form_services_category(self) -> None:
        harness = self._harness(
            [
                {"id": "mod:demo", "name": "Demo Mod", "group": "mods"},
                {"id": "discord", "name": "Discord", "group": "socials"},
            ]
        )
        categories = {cat.id: cat for cat in harness._all_service_categories()}
        self.assertNotIn("mods", categories)
        member_ids = [sid for cat in categories.values() for sid in cat.member_ids]
        self.assertNotIn("mod:demo", member_ids)
        self.assertIn("discord", member_ids)
        self.assertEqual(
            harness._augment_services_with_mods(
                [
                    {"id": "mod:demo", "group": "mods"},
                    {"id": "discord", "group": "socials"},
                ]
            ),
            [{"id": "discord", "group": "socials"}],
        )

    def test_service_domains_are_aggregated_and_deduplicated(self) -> None:
        harness = self._harness(
            [
                {
                    "id": "discord",
                    "parts": [
                        {"domains": ["discord.com", "cdn.discord.com"]},
                        {"domains": ["discord.com", "discord.gg"]},
                    ],
                }
            ]
        )
        self.assertEqual(
            harness._service_domains("discord"),
            ["discord.com", "cdn.discord.com", "discord.gg"],
        )
        self.assertEqual(harness._service_domains("missing"), [])


class _Harness:
    _all_service_presets = MainWindow._all_service_presets
    _all_service_categories = MainWindow._all_service_categories
    _augment_services_with_mods = MainWindow._augment_services_with_mods
    _service_mode_for = MainWindow._service_mode_for
    _service_domains = MainWindow._service_domains

    def _t(self, ru: str, en: str = "") -> str:
        return en or ru


if __name__ == "__main__":
    unittest.main()
