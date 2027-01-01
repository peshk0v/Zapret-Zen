from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

try:
    import certifi  # noqa: F401
except ImportError:
    certifi = types.ModuleType("certifi")
    certifi.where = lambda: ""
    sys.modules["certifi"] = certifi

if "zapret_zen.ui.theme" not in sys.modules:
    theme = types.ModuleType("zapret_zen.ui.theme")
    theme.ensure_theme_files = lambda *args, **kwargs: None
    sys.modules["zapret_zen.ui.theme"] = theme

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from zapret_zen.services import platform_compat as platform  # noqa: E402
from zapret_zen.services.strategy_meta import general_option_label  # noqa: E402
from zapret_zen.services.zapret_runtime import ZapretRuntimeBuilder  # noqa: E402


class _Storage:
    def __init__(self, root: Path) -> None:
        self.paths = types.SimpleNamespace(
            install_root=root,
            runtime_dir=root / "runtime",
            cache_dir=root / "cache",
            data_dir=root / "data",
        )

    def read_json(self, path: Path, default: object = None) -> object:
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default


class _Logger:
    def log(self, *_: object, **__: object) -> None:
        pass


def _builder(root: Path) -> ZapretRuntimeBuilder:
    return ZapretRuntimeBuilder(_Storage(root), _Logger(), types.SimpleNamespace(get=lambda: None))


def _write(target: Path, text: str = "@echo off\n") -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _bundle_ids(bundles: list[dict[str, object]]) -> list[str]:
    return [str(bundle["id"]) for bundle in bundles]


class StrategyBundleTests(unittest.TestCase):
    def _tree(self, root: Path) -> None:
        _write(root / "strategies" / "zapret" / "general.bat")
        _write(root / "strategies" / "zapret2-linux" / "general.bat")
        _write(root / "strategies" / "netzapret" / "Universal V14.bat")
        _write(root / "strategies" / "netzapret" / "lua" / "nz-video.lua", "return {}\n")
        (root / "strategies" / "netzapret" / "mod.json").write_text(
            json.dumps({"id": "netzapret", "name": "NetZapret"}),
            encoding="utf-8",
        )

    def test_strategies_come_from_the_root_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._tree(root)
            builder = _builder(root)
            with mock.patch.object(platform, "IS_LINUX", True):
                ids = _bundle_ids(builder.get_zapret_bundles(enabled_only=True))
            self.assertEqual(ids, ["base", "netzapret"])

    def test_new_folder_is_picked_up_without_code_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._tree(root)
            _write(root / "strategies" / "someone-else" / "custom.bat")
            builder = _builder(root)
            with mock.patch.object(platform, "IS_LINUX", True):
                bundles = builder.get_zapret_bundles(enabled_only=True)
            titles = {str(bundle["id"]): str(bundle["title"]) for bundle in bundles}
            self.assertEqual(titles["someone-else"], "someone-else")

    def test_bundle_title_comes_from_mod_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._tree(root)
            builder = _builder(root)
            with mock.patch.object(platform, "IS_LINUX", True):
                bundles = builder.get_zapret_bundles(enabled_only=True)
            titles = {str(bundle["id"]): str(bundle["title"]) for bundle in bundles}
            self.assertEqual(titles["netzapret"], "NetZapret")

    def test_windows_uses_zapret_folder_as_base(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._tree(root)
            builder = _builder(root)
            with mock.patch.object(platform, "IS_WINDOWS", True), mock.patch.object(
                platform, "IS_LINUX", False
            ), mock.patch.object(platform, "IS_MACOS", False):
                bundles = builder.get_zapret_bundles(enabled_only=True)
            paths = {str(bundle["id"]): Path(bundle["path"]) for bundle in bundles}
            self.assertEqual(paths["base"], root / "strategies" / "zapret")
            self.assertNotIn("windows-strategies", paths)

    def test_badge_comes_from_the_folder_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._tree(root)
            builder = _builder(root)
            with mock.patch.object(platform, "IS_LINUX", True):
                bundles = builder.get_zapret_bundles(enabled_only=True)
            netzapret = next(bundle for bundle in bundles if bundle["id"] == "netzapret")
            label = general_option_label(
                {
                    "id": "netzapret|Universal V14.bat",
                    "name": "Universal V14.bat",
                    "bundle": netzapret["title"],
                }
            )
            self.assertEqual(label, "(NetZapret) Universal V14.bat")
            self.assertEqual(
                general_option_label({"name": "general.bat", "bundle": ""}), "general.bat"
            )

    def test_legacy_engine_pack_is_used_when_strategies_are_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "runtime" / platform.RUNTIME_PACK / "general.bat")
            builder = _builder(root)
            with mock.patch.object(platform, "IS_LINUX", True):
                bundles = builder.get_zapret_bundles(enabled_only=True)
            self.assertEqual(_bundle_ids(bundles), ["base"])
            self.assertEqual(Path(bundles[0]["path"]), root / "runtime" / platform.RUNTIME_PACK)


if __name__ == "__main__":
    unittest.main()
