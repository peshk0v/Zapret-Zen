"""Regenerate the runtime golden snapshot from the Python reference builder.

The snapshot in ``core-rs/crates/zen-core/tests/fixtures/runtime/golden`` is
produced by ``ZapretRuntimeBuilder`` running on the synthetic fixture tree. The
Rust golden test compares its own output with that snapshot, so this script is
the only place where the expected files are created.

The Python builder's system-hosts write is disabled: writing the real
``C:\\Windows\\System32\\drivers\\etc\\hosts`` must never happen from a test.

Usage (from the repository root):

    .venv\\Scripts\\python.exe scripts\\generate_runtime_golden.py
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from zapret_zen.domain.models import AppPaths  # noqa: E402
from zapret_zen.services import zapret_runtime  # noqa: E402
from zapret_zen.services.storage import StorageManager  # noqa: E402
from zapret_zen.services.zapret_runtime import ZapretRuntimeBuilder  # noqa: E402

FIXTURE_ROOT = (
    REPO_ROOT / "core-rs" / "crates" / "zen-core" / "tests" / "fixtures" / "runtime"
)
GOLDEN_ROOT = FIXTURE_ROOT / "golden"
SELECTED_BUNDLE = "mods/bundle-one"
SELECTED_SCRIPT = "selected/selected-general.bat"
SERVICE_IDS = ["roblox", "league-of-legends", "youtube"]


class _Logger:
    def log(self, *_: object, **__: object) -> None:
        pass


class _Settings:
    def get(self) -> SimpleNamespace:
        return SimpleNamespace(selected_service_ids=SERVICE_IDS)


def _stage(root: Path) -> None:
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


def _paths(root: Path) -> AppPaths:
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


def build_expected(root: Path) -> Path:
    storage = StorageManager(_paths(root))
    builder = ZapretRuntimeBuilder(storage, _Logger(), _Settings())
    with (
        mock.patch.object(builder, "_apply_system_hosts_from_mods", return_value=None),
        mock.patch.object(zapret_runtime, "_strip_zone_identifier", return_value=None),
    ):
        return builder.prepare_active_zapret_runtime(
            root / SELECTED_BUNDLE, "bundle-one", SELECTED_SCRIPT
        )


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _stage(root)
        active_root = build_expected(root)
        if GOLDEN_ROOT.exists():
            shutil.rmtree(GOLDEN_ROOT)
        shutil.copytree(active_root, GOLDEN_ROOT)
    print(f"wrote golden snapshot to {GOLDEN_ROOT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
