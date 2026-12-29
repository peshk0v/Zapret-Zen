"""Thin adapter over the Rust update guard.

The startup state machine (``installed`` → ``launching`` → ``healthy`` /
``rolling_back`` / ``unhealthy``) and the external rollback script live in
``zen-supervisor``. This module only resolves the update-safe paths (it runs
before ``bootstrap``/Qt) and forwards calls to the native core.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from zapret_zen.runtime_env import (
    development_install_root,
    is_homebrew_path,
    is_packaged_runtime,
    packaged_install_root,
)
from zapret_zen.services import core_bridge


def _resolve_roots() -> tuple[Path, Path]:
    """Install root and data root, using only stdlib + runtime_env."""
    if is_packaged_runtime():
        install_root = packaged_install_root()
    else:
        install_root = development_install_root(__file__)
    portable_flag = install_root / "portable.flag"
    is_portable = not is_packaged_runtime() or (
        portable_flag.exists() and not is_homebrew_path(install_root)
    )
    if is_portable:
        return install_root, install_root
    from zapret_zen.services import platform_compat

    return install_root, platform_compat.user_data_root()


def _paths_json() -> str:
    install_root, data_root = _resolve_roots()
    root = Path(install_root)
    data = Path(data_root)
    return json.dumps(
        {
            "install_root": str(root),
            "core_dir": str(root / "core"),
            "runtime_dir": str(root / "runtime"),
            "configs_dir": str(root / "configs"),
            "default_packs_dir": str(root / "default_packs"),
            "mods_dir": str(root / "mods"),
            "merged_runtime_dir": str(root / "merged_runtime"),
            "backups_dir": str(data / "backups"),
            "cache_dir": str(data / "cache"),
            "logs_dir": str(data / "logs"),
            "data_dir": str(data / "data"),
            "ui_assets_dir": str(root / "ui_assets"),
            "themes_dir": str(root / "themes"),
            "is_portable": root == data,
        }
    )


def read_update_state() -> dict:
    payload = core_bridge.read_update_state_json(_paths_json())
    if not payload:
        return {}
    try:
        state = json.loads(payload)
    except ValueError:
        return {}
    return state if isinstance(state, dict) else {}


def write_update_state(**fields: object) -> dict:
    payload = core_bridge.write_update_state_json(
        _paths_json(), json.dumps(fields, ensure_ascii=False)
    )
    if not payload:
        return {}
    try:
        state = json.loads(payload)
    except ValueError:
        return {}
    return state if isinstance(state, dict) else {}


def clear_update_state() -> None:
    core_bridge.clear_update_state(_paths_json())


def clear_failed_update_state() -> None:
    core_bridge.clear_failed_update_state(_paths_json())


def confirm_launch_healthy() -> None:
    core_bridge.confirm_launch_healthy(_paths_json())


def start_manual_rollback(backup_id: str) -> bool:
    if not backup_id:
        return False
    started = core_bridge.start_manual_rollback(
        _paths_json(), backup_id, is_packaged_runtime(), os.getpid()
    )
    return bool(started)


def evaluate_startup_update_state() -> str:
    result = core_bridge.evaluate_startup_update_state(
        _paths_json(), is_packaged_runtime(), os.getpid()
    )
    return str(result or "continue")


# The Rust guard is Windows-only; expose the platform fact for callers/tests.
SUPPORTED = sys.platform.startswith("win")
