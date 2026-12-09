"""Thin adapter over the Rust update-backup manager.

Creating, listing, pruning, estimating and restoring update backups live in
``zen-supervisor::update_backups``; this module only maps the JSON result to
:class:`UpdateBackupInfo` for the UI.
"""

from __future__ import annotations

import json
from pathlib import Path

from zapret_zen.domain import UpdateBackupInfo
from zapret_zen.runtime_env import is_packaged_runtime
from zapret_zen.services import core_bridge
from zapret_zen.services.logging_service import LoggingManager
from zapret_zen.services.storage import StorageManager

#: Kept declarative for the UI and parity tests; the Rust manager owns the
#: actual copy/skip rules.
_PRESERVE_NAMES = (
    "data",
    "mods",
    "configs",
    "cache",
    "logs",
    "backups",
    "portable.flag",
)
_PRESERVE_PREFIX = "unins000"

_UPDATE_BACKUP_SUBDIR = "update"
_META_FILE = "backup.json"
_PAYLOAD_DIR = "payload"


class UpdateBackupManager:
    """Named backups of the install directory taken before an app update."""

    def __init__(self, storage: StorageManager, logging: LoggingManager) -> None:
        self.storage = storage
        self.logging = logging

    def _paths_json(self) -> str:
        return core_bridge.serialize_paths(self.storage.paths)

    def _info(self, payload: str | None) -> UpdateBackupInfo | None:
        if not payload:
            return None
        try:
            data = json.loads(payload)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        return UpdateBackupInfo(
            id=str(data.get("id", "")),
            version_from=str(data.get("version_from", "unknown")),
            created_at=str(data.get("created_at", "")),
            size_bytes=int(data.get("size_bytes", 0) or 0),
            path=str(data.get("path", "")),
        )

    def create_update_backup(self, version_from: str) -> UpdateBackupInfo | None:
        """Back up the replaceable files, returning their metadata."""
        info = self._info(
            core_bridge.create_update_backup_json(
                self._paths_json(), is_packaged_runtime(), str(version_from)
            )
        )
        if info is not None:
            self.logging.log(
                "info",
                "Update backup created",
                id=info.id,
                version_from=info.version_from,
                size_bytes=info.size_bytes,
            )
        return info

    def list_update_backups(self) -> list[UpdateBackupInfo]:
        """Backups sorted newest first."""
        payload = core_bridge.list_update_backups_json(self._paths_json())
        if not payload:
            return []
        try:
            items = json.loads(payload)
        except ValueError:
            return []
        if not isinstance(items, list):
            return []
        result: list[UpdateBackupInfo] = []
        for item in items:
            info = self._info(json.dumps(item)) if isinstance(item, dict) else None
            if info is not None:
                result.append(info)
        return result

    def get_backup(self, backup_id: str) -> UpdateBackupInfo | None:
        return self._info(
            core_bridge.get_update_backup_json(self._paths_json(), str(backup_id))
        )

    def prune(self, keep_count: int) -> int:
        """Keep the newest ``keep_count`` backups (clamped to 1–5)."""
        removed = core_bridge.prune_update_backups(self._paths_json(), int(keep_count))
        removed = int(removed or 0)
        if removed:
            self.logging.log("info", "Update backups pruned", removed=removed, keep=keep_count)
        return removed

    def estimate_total_size(self, keep_count: int) -> int:
        value = core_bridge.estimate_update_backups_size(
            self._paths_json(), int(keep_count)
        )
        return int(value or 0)

    def restore_update_backup(self, backup_id: str) -> bool:
        """Restore the payload over the installation directory."""
        return bool(
            core_bridge.restore_update_backup(
                self._paths_json(), is_packaged_runtime(), str(backup_id)
            )
        )
