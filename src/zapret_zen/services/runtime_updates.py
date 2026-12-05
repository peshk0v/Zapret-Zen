from __future__ import annotations

import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Callable

from zapret_zen.services import platform_compat as platform
from zapret_zen.services.github_network import GitHubNetworkClient
from zapret_zen.services.logging_service import LoggingManager
from zapret_zen.services.storage import StorageManager
from zapret_zen.services.zapret_v2_state import (
    YOUTUBE_WS_FILENAME,
    ensure_youtube_ws_mode_file,
    read_youtube_ws_mode,
)

# Файлы состояния, которые пишет пользователь или само приложение, а не архив
# обновления. После замены дерева runtime их значения возвращаем назад.
_PRESERVED_RUNTIME_FILES: tuple[str, ...] = (
    "utils/game_filter.enabled",
    "utils/youtube_ws.enabled",
    "utils/check_updates.enabled",
)
_PRESERVED_LIST_GLOBS: tuple[str, ...] = ("*-user.txt",)
_CORE_MARKERS: tuple[str, ...] = (
    f"bin/{platform.ENGINE_EXE}",
    "lua/zapret-lib.lua",
)


def _asset_rank(name: str, version: str) -> int:
    lowered = name.lower()
    if not lowered.endswith(".zip"):
        return -1
    expected = f"zapret-discord-youtube-{version.lower()}.zip" if version else ""
    if expected and lowered == expected:
        return 0
    if "-latest.zip" in lowered:
        return 1
    return 2


def select_zapret_release_asset(assets: object, version: str = "") -> dict | None:
    """Выбрать ассет релиза zapret-discord-youtube.

    Приоритет: ``zapret-discord-youtube-<version>.zip``, затем любой
    ``*-latest.zip``, затем любой ``*.zip``. Первый попавшийся .zip не берём:
    в релизе могут лежать вспомогательные архивы. zipball — последний резерв,
    он не ассет, а отдельное поле релиза.
    """
    ranked: list[tuple[int, int, dict]] = []
    for index, item in enumerate(list(assets or [])):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "") or "")
        rank = _asset_rank(name, version)
        if rank < 0:
            continue
        ranked.append((rank, index, item))
    if not ranked:
        return None
    ranked.sort(key=lambda entry: (entry[0], entry[1]))
    return ranked[0][2]


class RuntimeUpdateManager:
    """Download and install runtime updates (zapret, tg-ws-proxy)."""

    def __init__(
        self,
        storage: StorageManager,
        logging: LoggingManager,
        github: GitHubNetworkClient,
        stop_component: Callable[[str], Any],
        start_component: Callable[[str], Any],
        is_image_running: Callable[[str], bool],
        rebuild_snapshot: Callable[[], None],
        tg_running: Callable[[], bool] | None = None,
        probe_tgws_worker: Callable[[Path], tuple[bool, str]] | None = None,
        get_youtube_ws_mode: Callable[[], str] | None = None,
    ) -> None:
        self.storage = storage
        self.logging = logging
        self.github = github
        self._stop_component = stop_component
        self._start_component = start_component
        self._is_image_running = is_image_running
        self._rebuild_snapshot = rebuild_snapshot
        self._tg_running = tg_running
        self._probe_tgws_worker = probe_tgws_worker
        self._get_youtube_ws_mode = get_youtube_ws_mode

    def fetch_latest_zapret_release(self) -> dict[str, str]:
        api_url = "https://api.github.com/repos/Flowseal/zapret-discord-youtube/releases/latest"
        try:
            payload = self.github.github_json(api_url, timeout=20, purpose="zapret-release-metadata")
            if not isinstance(payload, dict):
                raise ValueError("Invalid zapret release metadata")
        except Exception as error:
            self.logging.log("warning", "Zapret release metadata fallback", error=str(error))
            return {
                "latest_version": "",
                "asset_url": "",
                "asset_name": "",
                "zipball_url": "https://codeload.github.com/Flowseal/zapret-discord-youtube/zip/refs/heads/main",
            }
        latest_version = str(payload.get("tag_name") or payload.get("name") or "").strip().lstrip("v")
        asset = select_zapret_release_asset(list(payload.get("assets") or []), latest_version)
        return {
            "latest_version": latest_version,
            "asset_url": str((asset or {}).get("browser_download_url", "")),
            "asset_name": str((asset or {}).get("name", "")),
            "zipball_url": str(payload.get("zipball_url") or ""),
        }

    def fetch_latest_tg_ws_proxy_release(self) -> dict[str, str]:
        api_url = "https://api.github.com/repos/Flowseal/tg-ws-proxy/releases/latest"
        fallback_url = "https://codeload.github.com/Flowseal/tg-ws-proxy/zip/refs/heads/main"
        try:
            payload = self.github.github_json(api_url, timeout=20, purpose="tg-ws-proxy-release-metadata")
            if not isinstance(payload, dict):
                raise ValueError("Invalid tg-ws-proxy release metadata")
        except Exception as error:
            self.logging.log("warning", "TG WS Proxy release metadata fallback", error=str(error))
            return {
                "latest_version": "",
                "source_url": fallback_url,
            }
        latest_version = str(payload.get("tag_name") or payload.get("name") or "").strip().lstrip("v")
        return {
            "latest_version": latest_version,
            "source_url": str(payload.get("zipball_url") or "").strip() or fallback_url,
        }

    def update_zapret_runtime(self) -> dict[str, str]:
        if platform.IS_LINUX:
            return {
                "status": "unsupported",
                "error": (
                    "На Linux движок nfqws2 собирается из исходников zapret2. "
                    "Обновите пакет zapret-zen (AUR/deb/rpm), а не Windows-архив."
                ),
            }
        release = self.fetch_latest_zapret_release()
        latest_version = str(release.get("latest_version", "")).strip()
        current_version = self.storage._detect_zapret_version()
        if latest_version and current_version == latest_version:
            return {"status": "up-to-date", "version": current_version}
        candidates = [
            (
                str(release.get("asset_url", "")).strip(),
                str(release.get("asset_name", "") or "zapret-release.zip"),
            ),
            (
                str(release.get("zipball_url", "")).strip(),
                "zapret-source.zip",
            ),
        ]
        candidates = [(url, name) for url, name in candidates if url]
        if not candidates:
            return {"status": "error", "error": "No zapret archive URL found"}
        return self._install_zapret_archive(version=latest_version or current_version, candidates=candidates)

    def _install_zapret_archive(self, *, version: str, candidates: list[tuple[str, str]]) -> dict[str, str]:
        current_version = self.storage._detect_zapret_version()
        if version and current_version == version:
            return {"status": "up-to-date", "version": current_version}
        runtime_root = self.storage.paths.runtime_dir / platform.RUNTIME_PACK
        was_running = self._is_image_running(platform.ENGINE_EXE)
        temp_root = Path(tempfile.mkdtemp(prefix="zapret_zen_zapret_update_"))
        try:
            last_error = ""
            source_root: Path | None = None
            for index, (archive_url, archive_name) in enumerate(candidates):
                try:
                    zip_path = temp_root / f"{index}_{Path(archive_name).name or 'zapret.zip'}"
                    self._download_to_file(archive_url, zip_path, timeout=75)
                    extract_root = temp_root / f"extract_{index}"
                    extract_root.mkdir(parents=True, exist_ok=True)
                    with zipfile.ZipFile(zip_path, "r") as archive:
                        archive.extractall(extract_root)
                    self._mark_executables(extract_root)
                    source_root = self._find_extracted_zapret_root(extract_root)
                    if source_root is not None:
                        break
                    last_error = f"Invalid zapret archive structure: {archive_name}"
                except Exception as error:
                    last_error = str(error)
                    self.logging.log("warning", "Zapret archive download failed", url=archive_url, error=last_error)
            if source_root is None:
                return {"status": "error", "error": last_error or "Invalid zapret archive"}
            if was_running:
                self._stop_component("zapret")
            state = self._capture_user_runtime_state(runtime_root, temp_root / "prev_state")
            backup = self.storage.create_backup(runtime_root, "pre-update-zapret")
            if runtime_root.exists():
                shutil.rmtree(runtime_root, ignore_errors=True)
            shutil.copytree(source_root, runtime_root, dirs_exist_ok=True)
            self._restore_user_runtime_state(runtime_root, state)
            if version:
                self._patch_zapret_local_version(runtime_root, version)
            self.storage.ensure_layout()
            self._rebuild_snapshot()
            if was_running:
                self._start_component("zapret")
            self.logging.log("info", "Zapret updated", version=version, backup=str(backup or ""))
            return {"status": "updated", "version": version or current_version}
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)

    def update_tg_ws_proxy_runtime(self) -> dict[str, str]:
        release = self.fetch_latest_tg_ws_proxy_release()
        latest_version = str(release.get("latest_version", "")).strip()
        current_version = self.storage._detect_tgws_version()
        if latest_version and current_version == latest_version:
            return {"status": "up-to-date", "version": current_version}
        candidates = [
            (str(release.get("source_url", "")).strip(), "tg-ws-proxy-source.zip"),
        ]
        candidates = [(url, name) for url, name in candidates if url]
        if not candidates:
            return {"status": "error", "error": "No tg-ws-proxy source archive found"}
        runtime_root = self.storage.paths.runtime_dir / "tg-ws-proxy"
        was_running = bool(self._tg_running()) if self._tg_running is not None else False
        temp_root = Path(tempfile.mkdtemp(prefix="zapret_zen_tgws_update_"))
        try:
            last_error = ""
            source_root: Path | None = None
            for index, (archive_url, archive_name) in enumerate(candidates):
                try:
                    zip_path = temp_root / f"{index}_{archive_name}"
                    self._download_to_file(archive_url, zip_path)
                    extract_root = temp_root / f"extract_{index}"
                    extract_root.mkdir(parents=True, exist_ok=True)
                    with zipfile.ZipFile(zip_path, "r") as archive:
                        archive.extractall(extract_root)
                    self._mark_executables(extract_root)
                    source_root = self._find_extracted_tgws_root(extract_root)
                    if source_root is not None:
                        break
                    last_error = f"Invalid tg-ws-proxy archive structure: {archive_name}"
                except Exception as error:
                    last_error = str(error)
                    self.logging.log("warning", "TG WS Proxy archive download failed", url=archive_url, error=last_error)
            if source_root is None:
                return {"status": "error", "error": last_error or "Invalid tg-ws-proxy archive"}
            if was_running:
                try:
                    self._stop_component("tg-ws-proxy")
                except Exception as error:
                    self.logging.log("warning", "TG WS Proxy stop before update failed", error=str(error))
            backup = None
            if runtime_root.exists():
                backup = self.storage.create_backup(runtime_root, "pre-update-tgws")
                shutil.rmtree(runtime_root, ignore_errors=True)
            shutil.copytree(source_root, runtime_root)
            self.storage.ensure_layout()
            probe_ok, probe_error = self._verify_tgws_runtime(runtime_root)
            if not probe_ok and backup is not None:
                self._restore_tgws_backup(backup, runtime_root)
                if was_running:
                    try:
                        self._start_component("tg-ws-proxy")
                    except Exception as error:
                        self.logging.log("warning", "TG WS Proxy restart after rollback failed", error=str(error))
                self.logging.log(
                    "error",
                    "TG WS Proxy update rolled back",
                    version=latest_version or current_version,
                    error=probe_error,
                    backup=str(backup),
                )
                return {"status": "rolled-back", "version": current_version, "error": probe_error}
            if not probe_ok:
                self.logging.log(
                    "error",
                    "TG WS Proxy update failed the startup probe",
                    version=latest_version or current_version,
                    error=probe_error,
                )
                return {"status": "error", "version": latest_version or current_version, "error": probe_error}
            self._rebuild_snapshot()
            if was_running:
                try:
                    self._start_component("tg-ws-proxy")
                except Exception as error:
                    self.logging.log("warning", "TG WS Proxy restart after update failed", error=str(error))
            self.logging.log(
                "info",
                "TG WS Proxy updated from source",
                version=latest_version or current_version,
                backup=str(backup or ""),
            )
            return {"status": "updated", "version": latest_version or current_version}
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)

    # --- Пользовательское состояние runtime поверх замены дерева ----------
    # Архив обновления приносит свои (обычно дефолтные или отсутствующие) файлы.
    # Настройки пользователя — источник истины; файлы, которых приложение не
    # ведёт (check_updates, ручные правки модов), переносим как есть.
    def _capture_user_runtime_state(self, runtime_root: Path, staging: Path) -> dict[str, Any]:
        state: dict[str, Any] = {"files": [], "lists": [], "staging": staging}
        if not runtime_root.exists():
            return state
        for rel in _PRESERVED_RUNTIME_FILES:
            source = runtime_root / rel
            if not source.is_file():
                continue
            try:
                data = source.read_bytes()
            except OSError as error:
                self.logging.log("warning", "Failed to read runtime state file", file=rel, error=str(error))
                continue
            state["files"].append((rel, data))
        lists_dir = runtime_root / "lists"
        if lists_dir.is_dir():
            staging_lists = staging / "lists"
            for pattern in _PRESERVED_LIST_GLOBS:
                for source in lists_dir.glob(pattern):
                    if not source.is_file():
                        continue
                    try:
                        staging_lists.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(source, staging_lists / source.name)
                    except OSError as error:
                        self.logging.log(
                            "warning", "Failed to preserve runtime list", file=source.name, error=str(error)
                        )
                    else:
                        state["lists"].append(source.name)
        return state

    def _restore_user_runtime_state(self, runtime_root: Path, state: dict[str, Any]) -> None:
        for rel, data in state.get("files", []):
            target = runtime_root / rel
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            except OSError as error:
                self.logging.log("warning", "Failed to restore runtime state file", file=rel, error=str(error))
        staging_lists = Path(state.get("staging", "")) / "lists"
        for name in state.get("lists", []):
            source = staging_lists / name
            target = runtime_root / "lists" / name
            try:
                if not source.is_file():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            except OSError as error:
                self.logging.log("warning", "Failed to restore runtime list", file=name, error=str(error))
        # Флаг из настроек важнее того, что лежал на диске (например, старый
        # файл после ручного копирования runtime).
        self._restore_youtube_ws_mode(runtime_root, None)

    # --- Youtube WS across runtime rebuilds -------------------------------
    # Архив обновления приносит свой (обычно отсутствующий) youtube_ws.enabled.
    # Приложение — источник истины: режим из настроек, а если настройки его не
    # задавали (старая установка) — тот, что был в runtime до замены дерева.
    def _read_previous_youtube_ws_mode(self, runtime_root: Path) -> str | None:
        path = runtime_root / "utils" / YOUTUBE_WS_FILENAME
        if not path.exists():
            return None
        return read_youtube_ws_mode(path)

    def _restore_youtube_ws_mode(self, runtime_root: Path, previous: str | None) -> None:
        mode = ""
        if self._get_youtube_ws_mode is not None:
            try:
                mode = str(self._get_youtube_ws_mode() or "")
            except Exception:
                mode = ""
        if not mode:
            mode = previous or ""
        if not mode:
            return
        try:
            ensure_youtube_ws_mode_file(runtime_root / "utils" / YOUTUBE_WS_FILENAME, mode)
        except (OSError, ValueError) as error:
            self.logging.log("warning", "Failed to preserve youtube ws mode after update", error=str(error))

    def _verify_tgws_runtime(self, runtime_root: Path) -> tuple[bool, str]:
        if self._probe_tgws_worker is None:
            return True, ""
        try:
            return self._probe_tgws_worker(runtime_root)
        except Exception as error:
            return False, f"Worker probe raised an error: {error}"

    def _restore_tgws_backup(self, backup: Path, runtime_root: Path) -> None:
        source = backup / runtime_root.name
        shutil.rmtree(runtime_root, ignore_errors=True)
        shutil.copytree(source, runtime_root, dirs_exist_ok=True)
        self.storage.ensure_layout()
        self._rebuild_snapshot()

    def _find_extracted_tgws_root(self, extract_root: Path) -> Path | None:
        candidates = [extract_root]
        candidates.extend(path for path in extract_root.iterdir() if path.is_dir())
        for candidate in candidates:
            if (candidate / "proxy" / "tg_ws_proxy.py").exists():
                return candidate
        for candidate in extract_root.rglob("*"):
            if candidate.is_dir() and (candidate / "proxy" / "tg_ws_proxy.py").exists():
                return candidate
        return None

    def _mark_executables(self, root: Path) -> None:
        """Linux: zip не хранит POSIX-права — выставляем +x движку и скриптам."""
        if platform.IS_WINDOWS:
            return
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if path.name == "nfqws2" or path.suffix in {".sh", ".py"}:
                try:
                    path.chmod(path.stat().st_mode | 0o111)
                except OSError:
                    continue

    def _download_to_file(self, url: str, destination: Path, timeout: int = 60) -> None:
        self.github.github_download(url, destination, timeout=timeout, purpose=f"download:{Path(destination).name}", min_bytes=1024)

    def _find_extracted_zapret_root(self, extract_root: Path) -> Path | None:
        """Найти корень распакованного zapret-discord-youtube.

        Корнем считается каталог, где есть ядро zapret2 (bin/winws2.exe) или
        lua-библиотека (lua/zapret-lib.lua). Архив только с v1-бинарником
        (bin/winws.exe) корнем не признаётся: заменять им runtime нельзя, иначе
        приложение останется без рабочего ядра.
        """
        if not extract_root.exists():
            return None
        candidates = [extract_root]
        candidates.extend(path for path in extract_root.iterdir() if path.is_dir())
        for candidate in candidates:
            if self._looks_like_zapret_core(candidate):
                return candidate
        for candidate in extract_root.rglob("*"):
            if candidate.is_dir() and self._looks_like_zapret_core(candidate):
                return candidate
        return None

    @staticmethod
    def _looks_like_zapret_core(root: Path) -> bool:
        if not (root / "bin").is_dir():
            return False
        for marker in _CORE_MARKERS:
            if (root / marker).is_file():
                return True
        return False

    def _patch_zapret_local_version(self, runtime_root: Path, version: str) -> None:
        version_file = runtime_root / ".service" / "version.txt"
        if version_file.is_file():
            # Файл версии главнее service.bat в _detect_zapret_version — пишем в оба.
            try:
                version_file.write_text(f"{version}\n", encoding="utf-8")
            except OSError:
                pass
        service_bat = runtime_root / "service.bat"
        if not service_bat.exists():
            return
        try:
            content = service_bat.read_text(encoding="utf-8", errors="ignore")
            updated = re.sub(
                r'(?im)^(\s*set\s+"?LOCAL_VERSION\s*=\s*)[^"\r\n]+("?\s*)$',
                rf"\g<1>{version}\2",
                content,
                count=1,
            )
            if updated != content:
                service_bat.write_text(updated, encoding="utf-8")
        except Exception:
            pass
