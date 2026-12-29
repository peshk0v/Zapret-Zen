"""Parity between the Python runtime builder and the Rust core.

The same synthetic tree is staged twice: one copy is processed by
``ZapretRuntimeBuilder`` / ``FilesManager``, the other by
``zapret_zen_core.prepare_runtime`` / collection functions. The test compares
the resulting file sets, every byte under the active runtime and every line of
``*.txt`` and ``.service/hosts``.

It also checks that ``core-rs/data/service_rules.json`` is a faithful export of
``services/service_rules.py`` by running ``scripts/check_service_rules.py``.

Run:

    .venv\\Scripts\\python.exe tests\\test_runtime_parity.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

try:
    import zapret_zen_core  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - depends on the local build
    zapret_zen_core = None

from zapret_zen.domain.models import AppPaths  # noqa: E402
from zapret_zen.services import core_bridge, zapret_runtime  # noqa: E402
from zapret_zen.services.files import FilesManager  # noqa: E402
from zapret_zen.services.storage import StorageManager  # noqa: E402
from zapret_zen.services.zapret_runtime import ZapretRuntimeBuilder  # noqa: E402

FIXTURE_ROOT = (
    REPO_ROOT / "core-rs" / "crates" / "zen-core" / "tests" / "fixtures" / "runtime"
)
SELECTED_BUNDLE = "mods/bundle-one"
SELECTED_SCRIPT = "selected/selected-general.bat"
SERVICE_IDS = ["roblox", "league-of-legends", "youtube"]
TG_PROXY_HOST = "127.0.0.1"


class _Logger:
    def log(self, *_: Any, **__: Any) -> None:
        pass


class _Settings:
    def get(self) -> SimpleNamespace:
        return SimpleNamespace(
            selected_service_ids=list(SERVICE_IDS),
            tg_proxy_host=TG_PROXY_HOST,
        )


def make_paths(root: Path) -> AppPaths:
    return AppPaths(
        install_root=root,
        core_dir=root / "core",
        runtime_dir=root / "runtime",
        configs_dir=root / "configs",
        default_packs_dir=root / "default_packs",
        mods_dir=root / "mods",
        merged_runtime_dir=root / "merged_runtime",
        backups_dir=root / "backups",
        cache_dir=root / "cache",
        logs_dir=root / "logs",
        data_dir=root / "data",
        ui_assets_dir=root / "ui_assets",
        themes_dir=root / "themes",
        is_portable=True,
    )


def stage_fixture(root: Path) -> AppPaths:
    """Copy the synthetic tree and make mod paths absolute."""
    for entry in FIXTURE_ROOT.iterdir():
        if entry.name == "golden":
            continue
        target = root / entry.name
        if entry.is_dir():
            shutil.copytree(entry, target)
        else:
            shutil.copy2(entry, target)

    installed_path = root / "data" / "installed_mods.json"
    installed = json.loads(installed_path.read_text(encoding="utf-8"))
    for item in installed:
        item["path"] = str((root / item["path"]).resolve())
    installed_path.write_text(
        json.dumps(installed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return make_paths(root)


def collect_files(root: Path) -> list[str]:
    return sorted(
        str(path.relative_to(root)).replace("\\", "/")
        for path in root.rglob("*")
        if path.is_file()
    )


def prepare_with_python(root: Path, paths: AppPaths) -> Path:
    builder = ZapretRuntimeBuilder(StorageManager(paths), _Logger(), _Settings())
    with (
        mock.patch.object(builder, "_apply_system_hosts_from_mods", return_value=None),
        mock.patch.object(zapret_runtime, "_strip_zone_identifier", return_value=None),
    ):
        return builder.prepare_active_zapret_runtime(
            root / SELECTED_BUNDLE, "bundle-one", SELECTED_SCRIPT
        )


def prepare_with_rust(root: Path, paths: AppPaths) -> tuple[Path, dict[str, Any]]:
    assert zapret_zen_core is not None
    settings = {
        "selected_service_ids": SERVICE_IDS,
        "selected_bundle_root": str(root / SELECTED_BUNDLE),
        "selected_bundle_id": "bundle-one",
        "selected_script_name": SELECTED_SCRIPT,
        "tg_proxy_host": TG_PROXY_HOST,
    }
    payload = zapret_zen_core.prepare_runtime(
        core_bridge.serialize_paths(paths),
        json.dumps(settings, ensure_ascii=False),
    )
    plan = json.loads(payload)
    return Path(plan["active_root"]), plan


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class RuntimeParityTests(unittest.TestCase):
    def test_service_rules_export_matches_python(self) -> None:
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "check_service_rules.py")],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_runtime_matches_python_byte_for_byte(self) -> None:
        with (
            tempfile.TemporaryDirectory() as python_tmp,
            tempfile.TemporaryDirectory() as rust_tmp,
        ):
            python_root = Path(python_tmp)
            python_paths = stage_fixture(python_root)
            python_active = prepare_with_python(python_root, python_paths)
            python_files = collect_files(python_active)

            rust_root = Path(rust_tmp)
            rust_paths = stage_fixture(rust_root)
            rust_active, plan = prepare_with_rust(rust_root, rust_paths)
            rust_files = collect_files(rust_active)

            self.assertEqual(rust_files, python_files)
            self.assertEqual(plan["files"], rust_files)
            self.assertFalse(any("disabled" in item for item in rust_files))
            self.assertTrue(plan["selected_script_copied"])

            for relative in python_files:
                with self.subTest(file=relative):
                    expected = (python_active / relative).read_bytes()
                    actual = (rust_active / relative).read_bytes()
                    self.assertEqual(actual, expected)

            # The explicit line comparison from the acceptance criteria.
            text_files = [
                item
                for item in python_files
                if item.endswith(".txt") or item == ".service/hosts"
            ]
            self.assertTrue(text_files)
            for relative in text_files:
                with self.subTest(lines=relative):
                    expected_lines = (
                        (python_active / relative)
                        .read_text(encoding="utf-8", errors="ignore")
                        .splitlines()
                    )
                    actual_lines = (
                        (rust_active / relative)
                        .read_text(encoding="utf-8", errors="ignore")
                        .splitlines()
                    )
                    self.assertEqual(actual_lines, expected_lines)

            self.assertEqual(
                collect_files(rust_paths.merged_runtime_dir / "zapret"), python_files
            )

            expected_hosts = [
                "1.2.3.4 bundle-one.example",
                "2.3.4.5 bundle-two.example",
                "23.47.124.101 tr.rbxcdn.com",
                "23.47.124.78 tr.rbxcdn.com",
            ]
            self.assertEqual(plan["hosts_entries"], expected_hosts)

    def test_conflicts_and_overrides_match_python(self) -> None:
        with (
            tempfile.TemporaryDirectory() as python_tmp,
            tempfile.TemporaryDirectory() as rust_tmp,
        ):
            python_root = Path(python_tmp)
            python_active = prepare_with_python(
                python_root, stage_fixture(python_root)
            )
            python_general = (
                (python_active / "lists" / "list-general.txt")
                .read_text(encoding="utf-8")
                .splitlines()
            )
            python_exclude = (
                (python_active / "lists" / "list-exclude.txt")
                .read_text(encoding="utf-8")
                .splitlines()
            )

            rust_root = Path(rust_tmp)
            rust_active, _ = prepare_with_rust(rust_root, stage_fixture(rust_root))
            rust_general = (
                (rust_active / "lists" / "list-general.txt")
                .read_text(encoding="utf-8")
                .splitlines()
            )
            rust_exclude = (
                (rust_active / "lists" / "list-exclude.txt")
                .read_text(encoding="utf-8")
                .splitlines()
            )

        self.assertEqual(rust_general, python_general)
        self.assertEqual(rust_exclude, python_exclude)
        self.assertIn("shared.com", rust_general)
        self.assertNotIn("shared.com", rust_exclude)
        self.assertIn("user-added.com", rust_general)
        self.assertNotIn("base-one.com", rust_general)


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class CollectionParityTests(unittest.TestCase):
    def test_read_collections_match_python(self) -> None:
        with (
            tempfile.TemporaryDirectory() as python_tmp,
            tempfile.TemporaryDirectory() as rust_tmp,
        ):
            python_paths = stage_fixture(Path(python_tmp))
            rust_paths = stage_fixture(Path(rust_tmp))
            python_files = FilesManager(StorageManager(python_paths), _Settings())
            paths_json = core_bridge.serialize_paths(
                rust_paths, {"tg_proxy_host": TG_PROXY_HOST}
            )

            for kind in ("domains", "exclude_domains", "all_ips", "ips"):
                with self.subTest(kind=kind):
                    self.assertEqual(
                        zapret_zen_core.read_collection(paths_json, kind),
                        python_files.read_collection(kind),
                    )

    def test_write_add_remove_match_python(self) -> None:
        with (
            tempfile.TemporaryDirectory() as python_tmp,
            tempfile.TemporaryDirectory() as rust_tmp,
        ):
            python_paths = stage_fixture(Path(python_tmp))
            rust_paths = stage_fixture(Path(rust_tmp))
            python_files = FilesManager(StorageManager(python_paths), _Settings())
            paths_json = core_bridge.serialize_paths(
                rust_paths, {"tg_proxy_host": TG_PROXY_HOST}
            )

            values = ["bundle-one.com", "new.example.com"]
            python_files.write_collection("domains", values)
            zapret_zen_core.write_collection(paths_json, "domains", values)
            self.assert_collections_match(python_files, paths_json)
            python_overrides = json.loads(
                (python_paths.data_dir / "file_overrides.json").read_text(
                    encoding="utf-8"
                )
            )
            rust_overrides = json.loads(
                (rust_paths.data_dir / "file_overrides.json").read_text(
                    encoding="utf-8"
                )
            )
            # `added` preserves the normalized input order; `removed` comes from
            # a Python set difference and is unordered by construction.
            self.assertEqual(
                rust_overrides["domains"]["added"],
                python_overrides["domains"]["added"],
            )
            self.assertEqual(
                set(rust_overrides["domains"]["removed"]),
                set(python_overrides["domains"]["removed"]),
            )

            raw = "extra.example.com, another.example.com\nthird.example.com"
            python_added = python_files.add_collection_values("domains", raw)
            rust_added = zapret_zen_core.add_collection_values(
                paths_json, "domains", raw
            )
            self.assertEqual(rust_added, python_added)
            self.assert_collections_match(python_files, paths_json)

            python_removed = python_files.remove_collection_value(
                "domains", "bundle-one.com"
            )
            rust_removed = zapret_zen_core.remove_collection_value(
                paths_json, "domains", "bundle-one.com"
            )
            self.assertEqual(rust_removed, python_removed)
            self.assert_collections_match(python_files, paths_json)

            python_files.remove_collection_value("ips", TG_PROXY_HOST)
            zapret_zen_core.remove_collection_value(paths_json, "ips", TG_PROXY_HOST)
            self.assert_collections_match(python_files, paths_json)

    def test_rebuild_materialized_collections_matches_python(self) -> None:
        with (
            tempfile.TemporaryDirectory() as python_tmp,
            tempfile.TemporaryDirectory() as rust_tmp,
        ):
            python_paths = stage_fixture(Path(python_tmp))
            rust_paths = stage_fixture(Path(rust_tmp))
            python_files = FilesManager(StorageManager(python_paths), _Settings())
            paths_json = core_bridge.serialize_paths(
                rust_paths, {"tg_proxy_host": TG_PROXY_HOST}
            )

            python_files.rebuild_materialized_collections()
            self.assertTrue(
                zapret_zen_core.rebuild_materialized_collections(paths_json)
            )

            expected = (
                python_paths.merged_runtime_dir / "_materialized_lists" / "lists"
            )
            actual = rust_paths.merged_runtime_dir / "_materialized_lists" / "lists"
            self.assertEqual(collect_files(actual), collect_files(expected))
            for relative in collect_files(expected):
                self.assertEqual(
                    (actual / relative).read_bytes(),
                    (expected / relative).read_bytes(),
                    relative,
                )

    def assert_collections_match(
        self, python_files: FilesManager, paths_json: str
    ) -> None:
        configs_dir = Path(json.loads(paths_json)["configs_dir"])
        for kind in ("domains", "exclude_domains", "all_ips", "ips"):
            with self.subTest(kind=kind):
                self.assertEqual(
                    zapret_zen_core.read_collection(paths_json, kind),
                    python_files.read_collection(kind),
                )
                python_path = python_files._collection_path(kind)
                rust_path = configs_dir / python_path.name
                self.assertEqual(rust_path.exists(), python_path.exists(), kind)
                if python_path.exists():
                    self.assertEqual(
                        rust_path.read_bytes(),
                        python_path.read_bytes(),
                        kind,
                    )


@unittest.skipIf(zapret_zen_core is None, "zapret_zen_core is not built")
class FacadeDelegationTests(unittest.TestCase):
    def test_runtime_builder_delegates_with_the_flag(self) -> None:
        with (
            tempfile.TemporaryDirectory() as python_tmp,
            tempfile.TemporaryDirectory() as rust_tmp,
        ):
            python_root = Path(python_tmp)
            python_active = prepare_with_python(
                python_root, stage_fixture(python_root)
            )
            expected_files = collect_files(python_active)

            rust_root = Path(rust_tmp)
            rust_paths = stage_fixture(rust_root)
            builder = ZapretRuntimeBuilder(
                StorageManager(rust_paths), _Logger(), _Settings()
            )
            with (
                mock.patch.dict(
                    os.environ, {core_bridge.ENV_FLAG: core_bridge.RUST_VALUE}
                ),
                mock.patch.object(
                    builder, "_apply_system_hosts_from_mods", return_value=None
                ),
                mock.patch.object(
                    zapret_runtime, "_strip_zone_identifier", return_value=None
                ),
            ):
                active = builder.prepare_active_zapret_runtime(
                    rust_root / SELECTED_BUNDLE, "bundle-one", SELECTED_SCRIPT
                )

            self.assertEqual(collect_files(active), expected_files)
            self.assertTrue(
                (active / "lists" / "list-general.txt").exists()
            )

    def test_files_manager_reads_through_rust_with_the_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = stage_fixture(Path(tmp))
            files = FilesManager(StorageManager(paths), _Settings())
            paths_json = core_bridge.serialize_paths(
                paths, {"tg_proxy_host": TG_PROXY_HOST}
            )
            with mock.patch.dict(
                os.environ, {core_bridge.ENV_FLAG: core_bridge.RUST_VALUE}
            ):
                for kind in ("domains", "exclude_domains", "all_ips", "ips"):
                    self.assertEqual(
                        files.read_collection(kind),
                        zapret_zen_core.read_collection(paths_json, kind),
                    )


class RuntimeLifecycleTests(unittest.TestCase):
    def test_python_builder_materializes_writable_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = stage_fixture(root)
            builder = ZapretRuntimeBuilder(StorageManager(paths), _Logger(), _Settings())
            with (
                mock.patch.object(core_bridge, "enabled", return_value=False),
                mock.patch.object(builder, "_apply_system_hosts_from_mods", return_value=None),
                mock.patch.object(zapret_runtime, "_strip_zone_identifier", return_value=None),
            ):
                active = builder.prepare_active_zapret_runtime(
                    root / SELECTED_BUNDLE, "bundle-one", SELECTED_SCRIPT
                )
            self.assertTrue((active / "bin" / "user" / "winws2").is_dir())

    def test_failed_python_build_removes_partial_active_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = stage_fixture(root)
            builder = ZapretRuntimeBuilder(StorageManager(paths), _Logger(), _Settings())
            with (
                mock.patch.object(core_bridge, "enabled", return_value=False),
                mock.patch.object(builder, "_apply_system_hosts_from_mods", return_value=None),
                mock.patch.object(zapret_runtime, "_strip_zone_identifier", return_value=None),
                mock.patch.object(
                    builder, "_apply_selected_service_rules", side_effect=RuntimeError("boom")
                ),
            ):
                with self.assertRaises(RuntimeError):
                    builder.prepare_active_zapret_runtime(
                        root / SELECTED_BUNDLE, "bundle-one", SELECTED_SCRIPT
                    )
            leftovers = list(paths.merged_runtime_dir.glob("_active_*"))
            self.assertEqual(leftovers, [])

    def test_cleanup_preserves_protected_active_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = stage_fixture(root)
            active = paths.merged_runtime_dir / "_active_1"
            stale = paths.merged_runtime_dir / "_active_2"
            active.mkdir(parents=True)
            stale.mkdir(parents=True)
            builder = ZapretRuntimeBuilder(StorageManager(paths), _Logger(), _Settings())
            builder._cleanup_inactive_zapret_runtimes(protected_root=active)
            self.assertTrue(active.is_dir())
            self.assertFalse(stale.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
