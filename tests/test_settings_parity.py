"""Parity of `SettingsManager.load()` and the Rust settings loader.

For every fixture in `core-rs/crates/zen-core/tests/fixtures/settings/` the test
runs the Python reference loader and `zapret_zen_core.settings_load_json` on two
copies of the same file and compares `dataclasses.asdict(settings)` with the
returned JSON object — including the absence of extra keys — plus the file each
side leaves on disk.

OS-dependent defaults (`language`, `theme`) are pinned with mocks: the Rust core
deliberately keeps `en`/`light` there, while Python detects the real values.

Run:

    .venv\\Scripts\\python.exe tests\\test_settings_parity.py
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

try:
    import zapret_zen_core  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - depends on the local build
    zapret_zen_core = None

from zapret_zen.domain.models import AppPaths, AppSettings
from zapret_zen.services import core_bridge
from zapret_zen.services.settings import SettingsManager
from zapret_zen.services.storage import StorageManager

FIXTURES = (
    REPO_ROOT
    / "core-rs"
    / "crates"
    / "zen-core"
    / "tests"
    / "fixtures"
    / "settings"
)

COMPONENTS: list[dict[str, Any]] = [
    {
        "id": "zapret",
        "name": "Zapret",
        "command": ["cmd.exe", "/c", "general.bat"],
        "enabled": True,
        "autostart": False,
    },
    {"id": "tg-ws-proxy", "name": "Tg-Ws-Proxy", "command": [], "enabled": True, "autostart": True},
    {"id": "dns-manager", "name": "DNS Manager", "command": [], "enabled": False, "autostart": False},
    {"id": "  ", "name": "No id"},
    "not-an-object",
]


def make_paths(data_dir: Path) -> AppPaths:
    """`AppPaths` with every directory pointing at one temporary data dir."""
    values: dict[str, Any] = {}
    for item in dataclasses.fields(AppPaths):
        if item.type is Path or str(item.type) == "Path":
            values[item.name] = data_dir
    return AppPaths(**values)


def stage(fixture: Path, root: Path) -> StorageManager:
    """Copy the fixture and a `components.json` into a fresh data directory."""
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(fixture, data_dir / "settings.json")
    (data_dir / "components.json").write_text(
        json.dumps(COMPONENTS), encoding="utf-8"
    )
    return StorageManager(make_paths(data_dir))


def load_with_python(
    fixture: Path, root: Path
) -> tuple[dict[str, Any], bytes]:
    storage = stage(fixture, root)
    with (
        mock.patch.object(SettingsManager, "_detect_system_language", return_value="en"),
        mock.patch.object(SettingsManager, "_detect_system_theme", return_value="light"),
    ):
        manager = SettingsManager(storage)
    values = dataclasses.asdict(manager.get())
    written = (root / "data" / "settings.json").read_bytes()
    return values, written


def load_with_rust(fixture: Path, root: Path) -> tuple[dict[str, Any], bytes]:
    assert zapret_zen_core is not None
    stage(fixture, root)
    path = root / "data" / "settings.json"
    values = json.loads(zapret_zen_core.settings_load_json(str(path)))
    written = path.read_bytes()
    return values, written


def fixture_names() -> list[str]:
    return sorted(item.name for item in FIXTURES.glob("*.json"))


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class SettingsParityTests(unittest.TestCase):
    def test_required_fixtures_exist(self) -> None:
        names = fixture_names()
        for required in (
            "empty.json",
            "legacy-midnight.json",
            "broken-types.json",
            "extra-keys.json",
            "full-valid.json",
        ):
            self.assertIn(required, names)
        self.assertGreaterEqual(len(names), 5, names)

    def test_fixtures_match_the_python_loader(self) -> None:
        expected_keys = set(AppSettings.__dataclass_fields__)
        for name in fixture_names():
            with self.subTest(fixture=name):
                fixture = FIXTURES / name
                with tempfile.TemporaryDirectory() as tmp:
                    python_values, python_written = load_with_python(
                        fixture, Path(tmp) / "python"
                    )
                with tempfile.TemporaryDirectory() as tmp:
                    rust_values, rust_written = load_with_rust(
                        fixture, Path(tmp) / "rust"
                    )

                self.assertEqual(rust_values, python_values)
                self.assertEqual(set(rust_values), expected_keys)
                self.assertEqual(json.loads(rust_written), rust_values)
                self.assertEqual(json.loads(python_written), python_values)
                # Byte-level: same keys, order, indentation and line endings.
                self.assertEqual(rust_written, python_written)

    def test_python_loader_still_normalizes_midnight(self) -> None:
        # Guards the reference itself: the fixture is only useful if the Python
        # path really performs the migration the Rust side is compared against.
        with tempfile.TemporaryDirectory() as tmp:
            values, _ = load_with_python(
                FIXTURES / "legacy-midnight.json", Path(tmp)
            )
        self.assertEqual(values["theme"], "dark")
        self.assertEqual(values["accent_color"], "#7380ff")

    def test_delegation_matches_the_python_loader(self) -> None:
        fixture = FIXTURES / "broken-types.json"
        with tempfile.TemporaryDirectory() as tmp:
            expected, _ = load_with_python(fixture, Path(tmp))

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {core_bridge.ENV_FLAG: core_bridge.RUST_VALUE}):
                values, written = load_with_python(fixture, Path(tmp))
        self.assertEqual(values, expected)
        self.assertEqual(json.loads(written), expected)

    def test_delegation_falls_back_when_rust_load_fails(self) -> None:
        fixture = FIXTURES / "extra-keys.json"
        with tempfile.TemporaryDirectory() as tmp:
            expected, _ = load_with_python(fixture, Path(tmp))

        with tempfile.TemporaryDirectory() as tmp:
            storage = stage(fixture, Path(tmp))
            with (
                mock.patch.dict(
                    os.environ, {core_bridge.ENV_FLAG: core_bridge.RUST_VALUE}
                ),
                mock.patch.object(core_bridge, "settings_load_json", return_value=None),
                mock.patch.object(
                    SettingsManager, "_detect_system_language", return_value="en"
                ),
                mock.patch.object(
                    SettingsManager, "_detect_system_theme", return_value="light"
                ),
            ):
                manager = SettingsManager(storage)
            self.assertEqual(dataclasses.asdict(manager.get()), expected)

    def test_update_merges_external_changes_and_bumps_routing_revision(self) -> None:
        fixture = FIXTURES / "full-valid.json"
        with tempfile.TemporaryDirectory() as tmp:
            storage = stage(fixture, Path(tmp))
            path = Path(tmp) / "data" / "settings.json"
            with (
                mock.patch.object(
                    SettingsManager, "_detect_system_language", return_value="en"
                ),
                mock.patch.object(
                    SettingsManager, "_detect_system_theme", return_value="light"
                ),
            ):
                manager = SettingsManager(storage)
                raw = json.loads(path.read_text(encoding="utf-8"))
                raw["theme"] = "oled"
                path.write_text(json.dumps(raw), encoding="utf-8")
                manager.update(
                    routing_rules=[
                        {
                            "id": "explicit",
                            "enabled": True,
                            "hostlist": ["external.example"],
                            "strategy_id": "base|general.bat",
                            "sections": [],
                        }
                    ]
                )
            written = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(written["theme"], "oled")
        self.assertEqual(written["routing_revision"], 4)
        self.assertEqual(written["routing_rules"][0]["id"], "explicit")

    def test_save_is_delegated_to_rust(self) -> None:
        fixture = FIXTURES / "full-valid.json"
        with tempfile.TemporaryDirectory() as tmp:
            storage = stage(fixture, Path(tmp))
            data_dir = Path(tmp) / "data"
            original = core_bridge.settings_save_json
            calls: list[tuple[str, str]] = []

            def recording(path: str, payload: str, **_: Any) -> str:
                calls.append((path, payload))
                return original(path, payload) or ""

            with (
                mock.patch.dict(
                    os.environ, {core_bridge.ENV_FLAG: core_bridge.RUST_VALUE}
                ),
                mock.patch.object(core_bridge, "settings_save_json", recording),
                mock.patch.object(
                    SettingsManager, "_detect_system_language", return_value="en"
                ),
                mock.patch.object(
                    SettingsManager, "_detect_system_theme", return_value="light"
                ),
            ):
                manager = SettingsManager(storage)
                manager.update(theme="light")

            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0][0].endswith("settings.json"))
            written = json.loads((data_dir / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(written, dataclasses.asdict(manager.get()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
