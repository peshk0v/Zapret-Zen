"""Thin adapter over the Rust self-update pipeline.

The release check, download, SHA-256 verification, extraction, staging,
launch and rollback all live in ``zen-supervisor`` (exposed through
``core_bridge``); this module only maps the UI's calls onto them and keeps the
public surface (``install_context``, ``fetch_latest_application_release`` and
friends) unchanged.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Callable

from zapret_zen import __version__, branding
from zapret_zen.domain import UpdateInfo
from zapret_zen.runtime_env import (
    development_install_root,
    is_packaged_runtime,
    packaged_install_root,
)
from zapret_zen.services import core_bridge
from zapret_zen.services.github_network import GitHubNetworkClient
from zapret_zen.services.install_method import (
    InstallContext,
    InstallMethod,
    detect_install_context,
)
from zapret_zen.services.logging_service import LoggingManager
from zapret_zen.services.storage import StorageManager

ProgressCallback = Callable[[float | None, int, int, str, str], None]


class UpdateManagedByPackageManager(RuntimeError):
    """The installation is owned by AUR and must be upgraded externally."""


class UpdateIntegrityError(RuntimeError):
    """A downloaded update did not match the release checksum."""


class UpdateChannelMismatch(RuntimeError):
    """A release belongs to a different release channel than this build."""


def _paths_json(
    install_root: Path,
    data_root: Path | None = None,
) -> str:
    root = Path(install_root)
    data = Path(data_root) if data_root is not None else root
    payload = {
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
    return json.dumps(payload)


def _state_paths_json() -> str:
    """Update-safe paths for the no-argument module helpers."""
    if is_packaged_runtime():
        root = packaged_install_root()
    else:
        root = development_install_root(__file__)
    return _paths_json(root)


def record_installed_build_stamp() -> None:
    """Persist when the running binary was applied (no-op in development)."""
    if not is_packaged_runtime():
        return
    core_bridge.record_installed_build_stamp(_state_paths_json(), True)


def _write_native_state_passthrough(fields: dict[str, object]) -> None:
    """Compatibility shim used by the guard adapter."""
    core_bridge.write_update_state_json(
        _state_paths_json(), json.dumps(fields, ensure_ascii=False)
    )


class UpdatesManager:
    """UI-facing wrapper: every operation delegates to the Rust core."""

    REPO_URL = "https://github.com/peshk0v/Zapret-Zen"

    def __init__(
        self,
        storage: StorageManager,
        logging: LoggingManager,
        *,
        processes: object | None = None,
        install_context: InstallContext | None = None,
    ) -> None:
        self.storage = storage
        self.logging = logging
        self.install_context = install_context or detect_install_context()
        raw_channel = getattr(self.install_context, "build_channel", "")
        parsed_channel = branding.parse_channel(raw_channel)
        self.build_channel = (
            parsed_channel
            if parsed_channel is not None
            else branding.current_channel()
        )
        recovery = getattr(processes, "with_github_connectivity_recovery", None)
        self.github = GitHubNetworkClient(
            logging,
            recovery_runner=recovery if callable(recovery) else None,
        )

    # ── Paths ───────────────────────────────────────────────────────────────
    def _paths_json(self) -> str:
        paths = getattr(self.storage, "paths", None)
        if paths is not None and hasattr(paths, "core_dir"):
            try:
                return core_bridge.serialize_paths(paths)
            except Exception:  # noqa: BLE001 - partial test namespaces
                pass
        root = getattr(paths, "install_root", None) or self.install_context.install_root
        data_root = None
        if paths is not None and getattr(paths, "cache_dir", None):
            data_root = Path(paths.cache_dir).parent
        return _paths_json(Path(root), data_root)

    # ── Context ─────────────────────────────────────────────────────────────
    @property
    def managed_by_package_manager(self) -> bool:
        return self.install_context.managed_by_package_manager

    @property
    def self_update_allowed(self) -> bool:
        return self.install_context.self_update_allowed

    @property
    def supports_silent_staging(self) -> bool:
        """Background download-and-install-on-next-launch for Windows and AppImage."""
        method = self.install_context.method
        return method in {
            InstallMethod.WINDOWS,
            InstallMethod.LINUX_APPIMAGE,
        } and not self.managed_by_package_manager

    @property
    def target_arch(self) -> str:
        return self.install_context.target_arch

    @property
    def update_channel(self) -> str:
        """Update channel dictated by the embedded build channel."""
        return branding.update_channel(self.build_channel)

    @property
    def effective_update_branch(self) -> str:
        """Release branch locked to the embedded channel (stable/beta)."""
        return branding.update_branch(self.build_channel)

    def _validate_release_channel(self, release: dict[str, object]) -> None:
        version = ""
        for key in ("version", "latest_version", "tag_name", "tag"):
            value = release.get(key)
            if value is not None and str(value).strip():
                version = str(value).strip()
                break
        if version and not branding.version_matches_channel(version, self.build_channel):
            raise UpdateChannelMismatch(
                f"Update {version} does not belong to the {self.build_channel} "
                "release channel."
            )

    # ── Release check ───────────────────────────────────────────────────────
    def check_updates(self) -> list[UpdateInfo]:
        release = self.fetch_latest_application_release()
        app_status = UpdateInfo(
            target="application",
            current_version=__version__,
            latest_version=str(release.get("latest_version", __version__)),
            status=str(release.get("status", "error")),
            changelog=str(release.get("body", "")),
        )
        cache_file = Path(getattr(self.storage.paths, "cache_dir", ".")) / "mods_index.json"
        try:
            cache_stamp = cache_file.stat().st_mtime
        except OSError:
            cache_stamp = 0.0
        stamp = str(cache_stamp)
        updates = [
            app_status,
            UpdateInfo(
                target="mods-index",
                current_version=stamp,
                latest_version=stamp,
                status="ready",
                changelog="Local sample index loaded",
            ),
        ]
        self.logging.log(
            "info",
            "Update check completed",
            items=len(updates),
            app_status=app_status.status,
        )
        return updates

    def fetch_latest_application_release(
        self,
        update_branch: str = "release",
        progress: ProgressCallback | None = None,
        force: bool = False,
    ) -> dict[str, object]:
        """Ask the Rust core for the newest release for this install method."""
        if self.install_context.manual_update_only:
            # macOS builds are replaced manually: never query or select an
            # update asset from another channel/platform.
            context = self.install_context
            return {
                "status": "error",
                "current_version": __version__,
                "latest_version": __version__,
                "error": context.block_reason,
                "html_url": f"{self.REPO_URL}/releases",
                "releases": [],
                "install_method": context.method.value,
                "managed_by_package_manager": False,
                "self_update_allowed": False,
                "requires_elevation": False,
                "package_manager_hint": context.package_manager_hint,
                "target_arch": context.target_arch,
                "build_channel": self.build_channel,
                "update_channel": self.update_channel,
                "update_branch": self.effective_update_branch,
            }
        if progress is not None:
            progress(None, 0, 0, "check", "")
        # The embedded build channel owns the update channel: a stable build
        # can never request beta and a beta build can never request stable,
        # regardless of a stale settings value or caller argument.
        effective_branch = self.effective_update_branch
        payload = core_bridge.check_app_update_json(
            self._paths_json(),
            __version__,
            self.install_context.method.value,
            self.install_context.target_arch,
            update_branch=effective_branch,
            force=bool(force),
        )
        if not payload:
            raise RuntimeError(
                "The native update checker is unavailable. Rebuild `zapret_zen_core`."
            )
        result = json.loads(payload)
        if not isinstance(result, dict):
            raise RuntimeError("The native update checker returned an invalid result.")
        if self._result_has_wrong_channel(result):
            if not force:
                # A stale cache entry from an older updater may still contain a
                # foreign-channel release. Re-check once without the cache.
                payload = core_bridge.check_app_update_json(
                    self._paths_json(),
                    __version__,
                    self.install_context.method.value,
                    self.install_context.target_arch,
                    update_branch=effective_branch,
                    force=True,
                )
                result = json.loads(payload) if payload else None
            if not isinstance(result, dict) or self._result_has_wrong_channel(result):
                return {
                    "status": "error",
                    "current_version": __version__,
                    "latest_version": __version__,
                    "error": (
                        "The release metadata for this update does not match "
                        f"the {self.build_channel} channel. No update was selected."
                    ),
                    "html_url": f"{self.REPO_URL}/releases",
                    "releases": [],
                    "install_method": self.install_context.method.value,
                    "managed_by_package_manager": self.managed_by_package_manager,
                    "self_update_allowed": self.self_update_allowed,
                    "requires_elevation": self.install_context.requires_elevation,
                    "package_manager_hint": self.install_context.package_manager_hint,
                    "target_arch": self.install_context.target_arch,
                    "build_channel": self.build_channel,
                    "update_channel": self.update_channel,
                    "update_branch": effective_branch,
                }
        result["build_channel"] = self.build_channel
        result["update_channel"] = self.update_channel
        result["update_branch"] = effective_branch
        return result

    def _result_has_wrong_channel(self, result: dict[str, object]) -> bool:
        status = str(result.get("status", "") or "").lower()
        if status not in {"available", "up-to-date"}:
            return False
        latest = str(result.get("latest_version", "") or "").strip()
        if not latest:
            return False
        return not branding.version_matches_channel(latest, self.build_channel)

    # ── Prepare / stage ─────────────────────────────────────────────────────
    def _require_self_update(self) -> None:
        if self.managed_by_package_manager or not self.install_context.self_update_allowed:
            raise UpdateManagedByPackageManager(self.install_context.block_reason)

    @staticmethod
    def download_status_for_release(release: dict[str, object]) -> str:
        """UI status key matching the mirror that serves the release asset."""
        source = str(release.get("source", "") or "").lower()
        url = str(release.get("asset_url", "") or "").lower()
        if source == "sourceforge" or "sourceforge" in url:
            return "download-sourceforge"
        if source == "codeberg" or "codeberg" in url:
            return "download-codeberg"
        return "download-github"

    def prepare_update(
        self,
        release: dict[str, object],
        progress: ProgressCallback | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, object]:
        """Download, verify and unpack the release asset."""
        self._require_self_update()
        self._validate_release_channel(release)
        download_status = self.download_status_for_release(release)
        if progress is not None:
            progress(None, 0, 0, download_status, str(release.get("asset_name", "")))

        def on_progress(
            stage: str,
            detail: str,
            fraction: object,
            received: object,
            total: object,
        ) -> bool:
            if is_cancelled is not None:
                try:
                    if is_cancelled():
                        return False
                except Exception:
                    pass
            if progress is not None:
                try:
                    fraction_value = (
                        float(fraction)
                        if isinstance(fraction, (int, float))
                        else None
                    )
                    mapped_status = download_status if stage == "download" else str(stage or "")
                    progress(
                        fraction_value,
                        int(received or 0),
                        int(total or 0),
                        mapped_status,
                        str(detail or ""),
                    )
                except Exception:
                    pass
            return True

        has_callbacks = progress is not None or is_cancelled is not None
        payload = core_bridge.prepare_app_update_json(
            self._paths_json(),
            json.dumps(release, ensure_ascii=False),
            self.install_context.method.value,
            self.install_context.target_arch,
            progress=on_progress if has_callbacks else None,
            is_cancelled=is_cancelled,
        )
        if not payload:
            raise RuntimeError("The native updater is unavailable. Rebuild `zapret_zen_core`.")
        prepared = json.loads(payload)
        if not isinstance(prepared, dict):
            raise RuntimeError("The native updater returned an invalid payload.")
        self._validate_release_channel(prepared)
        self.logging.log(
            "info",
            "App update prepared",
            version=str(prepared.get("version", "")),
            kind=str(prepared.get("kind", "")),
            build_channel=self.build_channel,
            update_channel=self.update_channel,
        )
        return prepared

    def prepare_local_update(self, update_path: str) -> dict[str, object]:
        """Validate a user-selected `.deb`/`.rpm`/`.tar.gz`/`.zip`."""
        self._require_self_update()
        payload = core_bridge.prepare_local_update_json(
            self._paths_json(),
            str(update_path),
            self.install_context.method.value,
        )
        if not payload:
            raise RuntimeError("The native updater is unavailable. Rebuild `zapret_zen_core`.")
        prepared = json.loads(payload)
        if not isinstance(prepared, dict):
            raise RuntimeError("The native updater returned an invalid payload.")
        self._validate_release_channel(prepared)
        return prepared

    def stage_prepared_update(self, prepared: dict[str, object]) -> dict[str, object]:
        """Move the payload into `cache/pending_update` for the next launch."""
        if not self.supports_silent_staging:
            raise RuntimeError(
                "Background update staging is only supported for the Windows portable build and the AppImage."
            )
        payload = core_bridge.stage_prepared_update_json(
            self._paths_json(), json.dumps(prepared, ensure_ascii=False)
        )
        if not payload:
            raise RuntimeError("Staging the update failed.")
        staged = json.loads(payload)
        if not isinstance(staged, dict):
            raise RuntimeError("Staging the update returned an invalid payload.")
        self.logging.log(
            "info",
            "App update staged for next launch",
            version=str(staged.get("version", "")),
            staging=str(staged.get("temp_root", "")),
        )
        return staged

    def staged_update_info(self) -> dict[str, object] | None:
        if not self.supports_silent_staging:
            core_bridge.discard_staged_update(self._paths_json())
            return None
        payload = core_bridge.staged_update_info_json(self._paths_json(), True)
        return json.loads(payload) if payload else None

    def consume_staged_update(self) -> dict[str, object] | None:
        if not self.supports_silent_staging:
            core_bridge.discard_staged_update(self._paths_json())
            return None
        payload = core_bridge.consume_staged_update_json(self._paths_json(), True)
        return json.loads(payload) if payload else None

    def discard_staged_update(self) -> None:
        core_bridge.discard_staged_update(self._paths_json())

    # ── Launch ─────────────────────────────────────────────────────────────
    def launch_update(
        self,
        prepared_update: dict[str, object],
        progress: ProgressCallback | None = None,
    ) -> dict[str, object]:
        """Run the platform updater for a prepared payload."""
        self._require_self_update()
        self._validate_release_channel(prepared_update)
        elevated = self.install_context.requires_elevation and _effective_uid() != 0
        if progress is not None:
            status = (
                "install-appimage"
                if self.install_context.method is InstallMethod.LINUX_APPIMAGE
                else "install-package"
            )
            progress(None, 0, 0, status, str(prepared_update.get("asset_name", "")))
        payload = core_bridge.launch_app_update_json(
            self._paths_json(),
            json.dumps(prepared_update, ensure_ascii=False),
            os.getpid(),
            sys.executable,
            bool(elevated),
        )
        if not payload:
            raise RuntimeError("The native updater is unavailable. Rebuild `zapret_zen_core`.")
        result = json.loads(payload)
        if not isinstance(result, dict):
            raise RuntimeError("The native updater returned an invalid result.")
        self.logging.log(
            "info",
            "App update launched",
            target_version=str(prepared_update.get("version", "")),
            mode=str(result.get("mode", "")),
        )
        return result

    # ── Version ordering ───────────────────────────────────────────────────
    @staticmethod
    def _version_key(version: str) -> tuple[int, ...]:
        native = core_bridge.update_version_key(str(version))
        return tuple(int(part) for part in native) if native else (0,)


def _effective_uid() -> int:
    return os.geteuid() if hasattr(os, "geteuid") else 0
