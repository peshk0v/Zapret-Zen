from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
import hashlib
import json
import re
import random
import shutil
import tempfile
import zipfile
import ctypes
import sys

from zapret_zen import __version__
from zapret_zen.domain import InstalledMod, ModIndexItem
from zapret_zen.services.github_network import GitHubNetworkClient
from zapret_zen.services import platform_compat as platform
from zapret_zen.services.logging_service import LoggingManager
from zapret_zen.services.merge import MergeEngine
from zapret_zen.services.settings import SettingsManager
from zapret_zen.services.storage import StorageManager
from zapret_zen.services.zapret_v2_state import (
    APP_GAME_FILTER_MODES,
    YOUTUBE_WS_MODES,
    settings_game_filter_mode,
)

_MODS_REPO_OWNER = "peshk0v"
_MODS_REPO = "Zapret-Mods"
_MODS_REPO_BRANCH = "main"
_MODS_REPO_URL = f"https://github.com/{_MODS_REPO_OWNER}/{_MODS_REPO}"
_MODS_RAW_BASE = f"https://raw.githubusercontent.com/{_MODS_REPO_OWNER}/{_MODS_REPO}/{_MODS_REPO_BRANCH}"
_MODS_MIRROR_BASE = f"https://cdn.jsdelivr.net/gh/{_MODS_REPO_OWNER}/{_MODS_REPO}@{_MODS_REPO_BRANCH}"
_MODS_CONTENTS_API = f"https://api.github.com/repos/{_MODS_REPO_OWNER}/{_MODS_REPO}/contents"
_MODS_TREE_API = f"https://data.jsdelivr.com/v1/packages/gh/{_MODS_REPO_OWNER}/{_MODS_REPO}@{_MODS_REPO_BRANCH}"
_MODS_CATALOG_FILE = "mods_catalog.json"
_MODS_SKIP_DIRS = {".github", ".git"}
_MODS_REPO_FILE_SUFFIXES = {".bat", ".conf", ".txt", ".ps1", ".json", ".enabled", ".lua"}
_REPO_CATALOG_TTL_SECONDS = 6 * 3600
_EXCLUDED_MOD_FOLDERS = {"shizapret-mod"}
_LINUX_DEFAULT_MODS_MARKER = "linux_default_mods.json"
_LINUX_FIX_MOD_ID = "linux_hub-20260818130000"


def _is_excluded_mod(folder: str = "", mod_id: str = "", name: str = "") -> bool:
    text = f"{folder} {mod_id} {name}".lower()
    return "shizapret" in text or str(folder).strip().lower() in _EXCLUDED_MOD_FOLDERS

_GENERAL_SUFFIXES = (".bat", ".conf")


def _general_scripts(root: Path) -> list[Path]:
    """Strategy configs of either platform: Windows ``.bat`` and Linux ``.conf``."""
    found: list[Path] = []
    for suffix in _GENERAL_SUFFIXES:
        found.extend(
            path
            for path in root.glob(f"*{suffix}")
            if path.is_file() and not path.name.lower().startswith("service")
        )
    return found


# Репозитории, которые нельзя рассматривать как источник авто-обновления модов:
# общественный каталог Zapret-Mods и встроенный в приложение Flowseal/zapret-discord-youtube.
# Ключи — (owner, repo) в нижнем регистре.
_EXCLUDED_MOD_GITHUB_REPOS = frozenset({("peshk0v", "zapret-mods"), ("flowseal", "zapret-discord-youtube")})
# Ограничение GitHub API на число релизов на страницу: берём только первач списка.
_GITHUB_RELEASES_URL = "https://api.github.com/repos/{owner}/{repo}/releases"


def _parse_github_datetime(value: object) -> datetime | None:
    """Разобрать ISO-8601 строку (ч.з. GitHub ``published_at``) в aware UTC datetime.

    Принимает строки как с таймзоной (``2024-01-01T00:00:00Z``), так и без неё
    (naive). Naive-значения трактуем как UTC, чтобы сравнение с
    ``installed_at`` (``datetime.utcnow().isoformat()``, тоже без tz) было
    консистентным. Возвращает None, если строку разобрать нельзя.
    """
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        try:
            parsed = datetime.strptime(text, "%Y-%m-%dT%H:%M:%S")
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)

_MOD_SETTING_ENUMS = {
    "zapret_ipset_mode": {"loaded", "none", "any"},
    "zapret_game_filter_mode": set(APP_GAME_FILTER_MODES),
    # youtube_ws_mode приходит и из манифестов v2, и из UI-настроек.
    "youtube_ws_mode": set(YOUTUBE_WS_MODES),
    "tg_proxy_media_mode": {"default", "media_fix", "empty"},
}
# Схема zapret-zen-mod-v2 (Zapret-Mods) объявляет настройки короткими именами,
# а AppSettings/SettingsManager живут на полных. Алиасы — единственная точка,
# где короткая форма приводится к внутренней; без них settings из mod.json
# молча отбрасывались как «неизвестный ключ».
_MOD_SETTING_ALIASES = {
    "ipset_mode": "zapret_ipset_mode",
    "game_mode": "zapret_game_filter_mode",
    "game_filter_mode": "zapret_game_filter_mode",
    "udp_exclude_ports": "zapret_udp_exclude_ports",
}
_MOD_SETTING_STRINGS = {
    "zapret_udp_exclude_ports",
    "tg_proxy_host",
    "tg_proxy_dc_ip",
    "tg_proxy_cfproxy_domain",
    "tg_proxy_fake_tls_domain",
}
_MOD_SETTING_BOOLS = {"tg_proxy_cfproxy_enabled", "tg_proxy_cfproxy_priority"}
_MOD_SETTING_PORTS = {"tg_proxy_port"}
_MOD_SETTING_POSITIVE_INTS = {"tg_proxy_buf_kb", "tg_proxy_pool_size"}
MOD_SETTING_KEYS = (
    set(_MOD_SETTING_ENUMS) | _MOD_SETTING_STRINGS | _MOD_SETTING_BOOLS
    | _MOD_SETTING_PORTS | _MOD_SETTING_POSITIVE_INTS
)


def _normalize_mod_setting(key: str, value: object) -> object | None:
    if key in _MOD_SETTING_ENUMS:
        text = str(value).strip().lower()
        if key == "zapret_game_filter_mode":
            # Манифест мода может написать и app-level "tcpudp", и ядровое "all".
            # Неизвестное значение по-прежнему отбрасываем, а не глушим в disabled.
            if text not in APP_GAME_FILTER_MODES and text != "all":
                return None
            return settings_game_filter_mode(text)
        return text if text in _MOD_SETTING_ENUMS[key] else None
    if key in _MOD_SETTING_BOOLS:
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on"}
    if key in _MOD_SETTING_PORTS:
        try:
            port = int(value)
        except (TypeError, ValueError):
            return None
        return port if 1 <= port <= 65535 else None
    if key in _MOD_SETTING_POSITIVE_INTS:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return None
        return number if number > 0 else None
    if key in _MOD_SETTING_STRINGS:
        return str(value).strip()
    return None


class ModsManager:
    METADATA_FILENAME = "mod.json"
    UNKNOWN_AUTHOR = "неизвестен"
    ALLOWED_MOD_SUFFIXES = {".txt", ".conf", ".ps1", ".bat", ".json", ".lua"}
    _EMOJI_CHOICES = ["✨", "🪄", "🔥", "⚡", "🧩", "🎮", "🌐", "🛡️", "🚀", "💎", "📦", "🧪"]
    def __init__(
        self,
        storage: StorageManager,
        logging: LoggingManager,
        merge: MergeEngine,
        settings: SettingsManager,
        *,
        processes: object | None = None,
    ) -> None:
        self.storage = storage
        self.logging = logging
        self.merge = merge
        self.settings = settings
        recovery = getattr(processes, "with_github_connectivity_recovery", None)
        self.github = GitHubNetworkClient(logging, recovery_runner=recovery if callable(recovery) else None)
        self._repo_file_base: str | None = None
        self._repo_tree: list[object] | None = None
        self._repo_catalog: dict[str, dict[str, str]] = {}
        self._repo_discovered = False
        # Внутрипроцессный кэш релизов по owner/repo: один и тот же репозиторий
        # опрашиваем не чаще одного раза за проход проверки обновлений.
        self._release_cache: dict[str, list[object]] = {}
        self._installed_path = self.storage.paths.data_dir / "installed_mods.json"
        if not self._installed_path.exists():
            self.storage.write_json(self._installed_path, [])
        self._cleanup_orphaned_installed()
        self._cleanup_installed_duplicate_generals()
        # Все моды из каталога поставляются внутри приложения (sample_data/default_mods),
        # поэтому первый запуск/обновление поставки раскладывает их в mods/ без сети.
        self._seed_bundled_mods()
        # Подхватываем моды, уже лежащие в mods/ (например, после обновления или
        # ручного копирования), чтобы новая установка ничего не теряла. Раньше это
        # происходило при первом list_installed(), а тот теперь читает список без
        # авторегистрации, иначе list_installed() ↔ _auto_register_mods() уходили
        # в бесконечную рекурсию при любой неорфанной записи в installed_mods.json.
        self._auto_register_mods()
        self._apply_linux_default_mods()
        self._migrate_legacy_isolated_profiles()
        self._ensure_catalog_cache()

    _STALE_INDEX_IDS = {"unified-by-peshk0v"}

    # Манифесты v2 из Zapret-Mods; отсутствие core трактуется как этот же
    # контракт (так вели себя самые первые v2-манифесты). Явное другое значение
    # (например, "zapret" — v1) означает v1-стратегии и в runtime zapret2 не
    # допускается: иначе --dpi-desync попал бы в winws2.
    SUPPORTED_MOD_CORES = frozenset({"zapret2"})

    def _ensure_catalog_cache(self) -> None:
        """Make the embedded catalog available in the local index cache on first run."""
        try:
            settings = self.settings.get()
            if str(getattr(settings, "mods_index_url", "") or "").strip():
                return
            cache_path = self.storage.paths.cache_dir / "mods_index.json"
            raw = self.storage.read_json(cache_path, default=[]) or []
            if isinstance(raw, list) and raw:
                return
            if self._seed_embedded_catalog():
                self.logging.log("info", "Embedded mods catalog seeded")
        except Exception as error:
            self.logging.log("warning", "Embedded mods catalog seed failed", error=str(error))

    def _seed_embedded_catalog(self) -> bool:
        """Seed caches from the pinned catalog embedded in the Rust core."""
        try:
            from zapret_zen.services import core_bridge

            payload = core_bridge.mods_catalog_json()
            data = json.loads(payload) if isinstance(payload, str) and payload.strip() else payload
        except Exception:
            return False
        if not isinstance(data, dict) or not isinstance(data.get("mods"), list):
            return False
        index: list[dict[str, object]] = []
        catalog_data: dict[str, dict[str, str]] = {}
        for mod in data.get("mods") or []:
            if not isinstance(mod, dict):
                continue
            folder = str(mod.get("folder") or "").strip()
            mod_id = str(mod.get("id") or "").strip()
            name = str(mod.get("name") or mod_id).strip()
            if not mod_id or _is_excluded_mod(folder, mod_id, name):
                continue
            index.append(
                {
                    "id": mod_id,
                    "name": name or mod_id,
                    "description": str(mod.get("description") or ""),
                    "author": str(mod.get("author") or "") or self.UNKNOWN_AUTHOR,
                    "version": str(mod.get("version") or ""),
                    "source_url": str(mod.get("source_url") or "") or _MODS_REPO_URL,
                    "category": str(mod.get("category") or "").strip().lower() or "general",
                    "changelog": str(mod.get("changelog") or ""),
                }
            )
            catalog_data[mod_id] = {
                "dir": folder or mod_id,
                "emoji": str(mod.get("emoji") or "").strip(),
            }
        if not index:
            return False
        self.storage.write_json(self.storage.paths.cache_dir / "mods_index.json", index)
        self.storage.write_json(self.storage.paths.cache_dir / _MODS_CATALOG_FILE, catalog_data)
        self._repo_catalog = catalog_data
        return True

    def fetch_index(self, *, refresh_remote: bool = False) -> list[ModIndexItem]:
        settings = self.settings.get()
        cache_path = self.storage.paths.cache_dir / "mods_index.json"
        if settings.mods_index_url:
            if refresh_remote:
                try:
                    payload = self.github.github_json(settings.mods_index_url, timeout=10, purpose="mods-index", retry=False)
                    if isinstance(payload, list):
                        payload = [item for item in payload if isinstance(item, dict) and item.get("id") not in self._STALE_INDEX_IDS]
                    self.storage.write_json(cache_path, payload)
                    self.logging.log("info", "Mods index refreshed from URL", url=settings.mods_index_url)
                except Exception as error:
                    self.logging.log("warning", "Failed to refresh mods index from URL", url=settings.mods_index_url, error=str(error))
        elif not self._repo_discovered and (refresh_remote or not self._repo_catalog_present_and_fresh()):
            self._repo_discovered = True
            try:
                self.discover_repo_catalog()
            except Exception as error:
                self.logging.log("warning", "Failed to discover Zapret-Mods catalog", error=str(error))
        raw = self.storage.read_json(cache_path, default=[]) or []
        if not raw and not settings.mods_index_url:
            if self._seed_embedded_catalog():
                raw = self.storage.read_json(cache_path, default=[]) or []
        if isinstance(raw, list):
            raw = [
                item
                for item in raw
                if isinstance(item, dict)
                and item.get("id") not in self._STALE_INDEX_IDS
                and not _is_excluded_mod("", str(item.get("id", "")), str(item.get("name", "")))
            ]
        return [ModIndexItem(**item) for item in raw]

    def discover_repo_catalog(self) -> bool:
        file_base = self._select_repo_file_base()
        if not file_base:
            self.logging.log("info", "Zapret-Mods sources unavailable, catalog skipped")
            return False
        folders = self._repo_mod_folders()
        if not folders:
            self.logging.log("warning", "Zapret-Mods folders listing unavailable")
            return False
        catalog: list[dict[str, object]] = []
        catalog_data: dict[str, dict[str, str]] = {}
        seen_ids: set[str] = set()
        for folder in folders:
            try:
                meta = self._repo_mod_metadata(file_base, folder)
            except Exception as error:
                self.logging.log("warning", "Zapret-Mods catalog metadata read failed", folder=folder, error=str(error))
                continue
            if not isinstance(meta, dict):
                continue
            if _is_excluded_mod(folder, str(meta.get("id", "") or ""), str(meta.get("name", "") or "")):
                continue
            mod_id = str(meta.get("id", "") or "").strip()
            if not mod_id or mod_id in seen_ids:
                continue
            seen_ids.add(mod_id)
            category = str(meta.get("category", "") or "").strip().lower() or "general"
            catalog.append(
                {
                    "id": mod_id,
                    "name": str(meta.get("name", "") or "") or mod_id,
                    "description": str(meta.get("description", "") or ""),
                    "author": str(meta.get("author", "") or "") or self.UNKNOWN_AUTHOR,
                    "version": str(meta.get("version", "") or ""),
                    "source_url": str(meta.get("source_url", "") or "") or _MODS_REPO_URL,
                    "category": category,
                    "changelog": str(meta.get("changelog", "") or ""),
                }
            )
            catalog_data[mod_id] = {"dir": folder, "emoji": str(meta.get("emoji", "") or "").strip()}
        if not catalog:
            self.logging.log("warning", "Zapret-Mods catalog is empty")
            return False
        self.storage.write_json(self.storage.paths.cache_dir / "mods_index.json", catalog)
        self.storage.write_json(self.storage.paths.cache_dir / _MODS_CATALOG_FILE, catalog_data)
        self._repo_catalog = catalog_data
        self.logging.log("info", "Zapret-Mods catalog discovered", mods=len(catalog), source=file_base)
        return True

    def _repo_catalog_present_and_fresh(self) -> bool:
        cache_path = self.storage.paths.cache_dir / "mods_index.json"
        try:
            if not cache_path.exists():
                return False
            if not (self.storage.read_json(cache_path, default=[]) or []):
                return False
            return (datetime.now() - datetime.fromtimestamp(cache_path.stat().st_mtime)).total_seconds() < _REPO_CATALOG_TTL_SECONDS
        except Exception:
            return False

    def _repo_catalog_entry(self, mod_id: str) -> dict[str, str]:
        if not self._repo_catalog:
            try:
                data = self.storage.read_json(self.storage.paths.cache_dir / _MODS_CATALOG_FILE, default={}) or {}
                self._repo_catalog = data if isinstance(data, dict) else {}
            except Exception:
                self._repo_catalog = {}
        return dict(self._repo_catalog.get(mod_id, {}) or {})

    def _select_repo_file_base(self) -> str | None:
        if self._repo_file_base is not None:
            return self._repo_file_base or None
        for base in (_MODS_RAW_BASE, _MODS_MIRROR_BASE):
            if self.github.probe_url(f"{base}/README.md", timeout=6):
                self._repo_file_base = base
                return base
        self._repo_file_base = ""
        return None

    def _repo_mod_folders(self) -> list[str]:
        folders: list[str] = []
        try:
            entries = self.github.github_json(_MODS_CONTENTS_API, timeout=10, purpose="zapret-mods-listing", retry=False)
            if isinstance(entries, list):
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    if str(entry.get("type", "") or "").lower() not in {"dir", "directory"}:
                        continue
                    name = str(entry.get("name", "") or "").strip()
                    if name and name not in _MODS_SKIP_DIRS and not _is_excluded_mod(name):
                        folders.append(name)
        except Exception:
            folders = []
        if folders:
            return sorted(folders)
        for node in self._repo_tree_files():
            if not isinstance(node, dict):
                continue
            if str(node.get("type", "") or "").lower() not in {"dir", "directory"}:
                continue
            name = str(node.get("name", "") or "").strip()
            if name and name not in _MODS_SKIP_DIRS and not _is_excluded_mod(name):
                folders.append(name)
        return sorted(folders)

    def _repo_tree_files(self) -> list[object]:
        if self._repo_tree is None:
            try:
                payload = self.github.github_json(_MODS_TREE_API, timeout=12, purpose="zapret-mods-tree", retry=False)
                files = payload.get("files") if isinstance(payload, dict) else None
                self._repo_tree = files if isinstance(files, list) else []
            except Exception:
                self._repo_tree = []
        return list(self._repo_tree)

    def _repo_mod_metadata(self, file_base: str, folder: str) -> dict[str, object]:
        payload = self.github.github_json(f"{file_base}/{folder}/mod.json", timeout=10, purpose="zapret-mods-metadata", retry=False)
        return payload if isinstance(payload, dict) else {}

    def _repo_folder_files(self, folder: str) -> list[str]:
        try:
            entries = self.github.github_json(f"{_MODS_CONTENTS_API}/{folder}", timeout=12, purpose="zapret-mods-files", retry=False)
            if isinstance(entries, list):
                rel: list[str] = []
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    name = str(entry.get("name", "") or "").strip()
                    if not name:
                        continue
                    if str(entry.get("type", "") or "").lower() in {"dir", "directory"}:
                        rel.extend(f"{name}/{sub}" for sub in self._repo_folder_files(f"{folder}/{name}"))
                    else:
                        rel.append(name)
                if rel:
                    return self._filter_repo_mod_files(rel)
        except Exception:
            pass
        prefix = f"{folder}/"
        tree_rel = self._flatten_repo_tree(self._repo_tree_files())
        return self._filter_repo_mod_files([path[len(prefix):] for path in tree_rel if path.startswith(prefix)])

    @staticmethod
    def _flatten_repo_tree(nodes: list[object]) -> list[str]:
        result: list[str] = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            name = str(node.get("name", "") or "").strip()
            if not name:
                continue
            if str(node.get("type", "") or "").lower() in {"dir", "directory"}:
                result.extend(f"{name}/{sub}" for sub in ModsManager._flatten_repo_tree(node.get("files") or []))
            else:
                result.append(name)
        return result

    @staticmethod
    def _filter_repo_mod_files(rels: list[str]) -> list[str]:
        result: list[str] = []
        for rel in rels:
            rel = str(rel or "").replace("\\", "/")
            if not rel or Path(rel).suffix.lower() not in _MODS_REPO_FILE_SUFFIXES:
                continue
            parts = Path(rel).parts
            if ".github" in parts or ".git" in parts:
                continue
            if rel.startswith(".") or "/." in rel:
                continue
            if rel == "mod.json":
                result.append(rel)
                continue
            name = rel.rsplit("/", 1)[-1].lower()
            if name.startswith(("readme", "license", "changelog")):
                continue
            result.append(rel)
        return sorted(set(result))

    def _read_installed(self) -> list[InstalledMod]:
        """Прочитать installed_mods.json без авторегистрации (без побочных эффектов)."""
        raw = self.storage.read_json(self._installed_path, default=[]) or []
        if not isinstance(raw, list):
            return []
        result: list[InstalledMod] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                result.append(InstalledMod(**item))
            except TypeError:
                continue
        return result

    def list_installed(self) -> list[InstalledMod]:
        self._auto_register_mods()
        return self._read_installed()

    def _bundled_mods_root(self) -> Path | None:
        candidates = (
            self.storage.paths.data_dir.parent / "sample_data" / "default_mods",
            self.storage.paths.install_root / "sample_data" / "default_mods",
        )
        for candidate in candidates:
            if candidate.is_dir():
                return candidate
        return None

    def _bundled_mods_signature(self, root: Path) -> str:
        digest = hashlib.sha256()
        for folder in sorted(path for path in root.iterdir() if path.is_dir()):
            if not (folder / self.METADATA_FILENAME).is_file():
                continue
            for path in sorted(entry for entry in folder.rglob("*") if entry.is_file()):
                digest.update(path.relative_to(root).as_posix().encode("utf-8"))
                digest.update(b"\0")
                digest.update(path.read_bytes())
                digest.update(b"\0")
        return digest.hexdigest()

    def _seed_bundled_mods(self) -> None:
        """Install all mods shipped inside the app into the writable mods dir.

        The bundled tree is the source of truth (the online catalog is not
        refreshed); a marker keyed by the bundle contents avoids resurrecting
        a mod the user removed during the same app version.
        """
        root = self._bundled_mods_root()
        if root is None:
            return
        marker_path = self.storage.paths.data_dir / "bundled_mods_seeded.json"
        try:
            signature = self._bundled_mods_signature(root)
            marker = self.storage.read_json(marker_path, default={}) or {}
        except Exception:
            return
        if isinstance(marker, dict) and marker.get("signature") == signature:
            return
        mods_dir = self.storage.paths.mods_dir
        try:
            mods_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        seeded: list[str] = []
        for folder in sorted(path for path in root.iterdir() if path.is_dir()):
            meta_path = folder / self.METADATA_FILENAME
            if not meta_path.is_file():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            if not isinstance(meta, dict):
                continue
            mod_id = str(meta.get("id") or folder.name).strip() or folder.name
            if _is_excluded_mod(folder.name, mod_id, str(meta.get("name", "") or "")):
                continue
            core = str(meta.get("core", "zapret2") or "zapret2").strip().lower()
            if core not in self.SUPPORTED_MOD_CORES:
                continue
            target = mods_dir / mod_id
            try:
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(folder, target)
            except Exception as error:
                self.logging.log("warning", "Bundled mod seed failed", mod_id=mod_id, error=str(error))
                continue
            seeded.append(mod_id)
        try:
            self.storage.write_json(
                marker_path,
                {"signature": signature, "mods": sorted(seeded)},
            )
        except Exception:
            pass
        if seeded:
            self.logging.log("info", "Bundled mods seeded", mods=sorted(seeded))

    def _auto_register_mods(self) -> None:
        mods_dir = self.storage.paths.mods_dir
        if not mods_dir.exists():
            return
        installed = self.storage.read_json(self._installed_path, default=[]) or []
        if not isinstance(installed, list):
            installed = []
        registered_ids = {item.get("id") for item in installed if isinstance(item, dict)}
        changed = False
        for mod_dir in sorted(mods_dir.iterdir()):
            if not mod_dir.is_dir():
                continue
            meta_path = mod_dir / self.METADATA_FILENAME
            if not meta_path.is_file():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            if not isinstance(meta, dict):
                continue
            mod_id = str(meta.get("id") or mod_dir.name).strip() or mod_dir.name
            if mod_id in registered_ids:
                continue
            if _is_excluded_mod(mod_dir.name, mod_id, str(meta.get("name", "") or "")):
                continue
            if str(meta.get("core", "zapret2") or "").strip().lower() not in self.SUPPORTED_MOD_CORES:
                self.logging.log(
                    "warning",
                    "Skipping mod built for another zapret core",
                    mod_id=mod_id,
                    core=str(meta.get("core", "")),
                )
                continue
            general_scripts = sorted(
                script.name for script in _general_scripts(mod_dir)
            )
            lists_exist = (mod_dir / "lists").is_dir() and any((mod_dir / "lists").iterdir())
            if not general_scripts and not lists_exist:
                continue
            emoji = str(meta.get("emoji", "") or "").strip()
            entry = InstalledMod(
                id=mod_id,
                version=str(meta.get("version", datetime.utcnow().strftime("%Y.%m.%d"))),
                path=str(mod_dir),
                name=str(meta.get("name", mod_id)),
                author=str(meta.get("author", self.UNKNOWN_AUTHOR)),
                description=str(meta.get("description", "")),
                source_url=str(meta.get("source_url", "")),
                enabled=False,
                source_type="zapret_bundle",
                general_scripts=general_scripts,
                emoji=emoji or random.choice(self._EMOJI_CHOICES),
            )
            installed.append(asdict(entry))
            changed = True
            registered_ids.add(mod_id)
            self.logging.log("info", "Auto-registered mod from disk", mod_id=mod_id, path=str(mod_dir))
        if changed:
            self.storage.write_json(self._installed_path, installed)

    @staticmethod
    def _is_linux_fix_mod(item: InstalledMod) -> bool:
        mod_id = str(getattr(item, "id", "") or "").strip().lower()
        name = str(getattr(item, "name", "") or "").strip().lower()
        folder = Path(str(getattr(item, "path", "") or "")).name.lower()
        return (
            mod_id == _LINUX_FIX_MOD_ID
            or mod_id.startswith("linux_hub")
            or name == "linux fix"
            or folder in {"linux-fix", "linux fix"}
            or folder.startswith("linux_hub")
        )

    def _apply_linux_default_mods(self) -> None:
        """Enable Linux Fix once on Linux, preserving a later manual opt-out."""
        if not platform.IS_LINUX:
            return
        marker_path = self.storage.paths.data_dir / _LINUX_DEFAULT_MODS_MARKER
        try:
            marker = self.storage.read_json(marker_path, default={}) or {}
        except Exception:
            marker = {}
        try:
            applied_version = int(marker.get("version", 0) or 0) if isinstance(marker, dict) else 0
        except (TypeError, ValueError):
            applied_version = 0
        if applied_version >= 1:
            return
        installed = self.list_installed()
        target = next((item for item in installed if self._is_linux_fix_mod(item)), None)
        if target is None:
            return
        if not target.enabled:
            self.set_enabled(target.id, True)
            self.logging.log("info", "Enabled default Linux mod", mod_id=target.id)
        else:
            enabled_ids = sorted(item.id for item in installed if item.enabled)
            if list(self.settings.get().enabled_mod_ids or []) != enabled_ids:
                self.settings.update(enabled_mod_ids=enabled_ids)
        try:
            self.storage.write_json(
                marker_path,
                {"version": 1, "mod_id": str(target.id)},
            )
        except Exception:
            pass

    def move(self, mod_id: str, direction: int) -> list[InstalledMod]:
        installed = self.list_installed()
        index = next((i for i, item in enumerate(installed) if item.id == mod_id), -1)
        if index < 0:
            return installed
        target = max(0, min(len(installed) - 1, index + direction))
        if target == index:
            return installed
        item = installed.pop(index)
        installed.insert(target, item)
        self.storage.write_json(self._installed_path, [asdict(entry) for entry in installed])
        self.merge.rebuild()
        return installed

    def set_emoji(self, mod_id: str, emoji: str) -> InstalledMod:
        installed = self.list_installed()
        entry = next(item for item in installed if item.id == mod_id)
        entry.emoji = emoji.strip() or entry.emoji
        self.storage.write_json(self._installed_path, [asdict(item) for item in installed])
        return entry

    def update_metadata(
        self,
        mod_id: str,
        *,
        name: str,
        description: str,
        author: str,
        version: str,
    ) -> InstalledMod:
        installed = self.list_installed()
        entry = next(item for item in installed if item.id == mod_id)
        entry.name = name.strip() or entry.name or mod_id
        entry.description = description.strip()
        entry.author = author.strip() or entry.author or self.UNKNOWN_AUTHOR
        entry.version = version.strip() or entry.version or datetime.utcnow().strftime("%Y.%m.%d")
        self.storage.write_json(self._installed_path, [asdict(item) for item in installed])
        self._write_mod_metadata_file(entry)
        self.logging.log("info", "Mod metadata updated", mod_id=mod_id)
        return entry

    def create_empty(self, *, name: str, description: str = "", author: str = UNKNOWN_AUTHOR) -> InstalledMod:
        mod_id = self._unique_mod_id(name or "custom-mod")
        target_dir = self.storage.paths.mods_dir / mod_id
        (target_dir / "lists").mkdir(parents=True, exist_ok=True)
        (target_dir / "utils").mkdir(parents=True, exist_ok=True)
        (target_dir / "lists" / "list-general.txt").write_text("", encoding="utf-8")
        installed = self.list_installed()
        entry = InstalledMod(
            id=mod_id,
            version=datetime.utcnow().strftime("%Y.%m.%d"),
            path=str(target_dir),
            name=name.strip() or mod_id,
            author=author.strip() or self.UNKNOWN_AUTHOR,
            description=description.strip(),
            enabled=False,
            source_type="zapret_bundle",
            general_scripts=[],
            emoji=random.choice(self._EMOJI_CHOICES),
        )
        installed.insert(0, entry)
        self.storage.write_json(self._installed_path, [asdict(item) for item in installed])
        self._write_mod_metadata_file(entry)
        self.logging.log("info", "Empty mod created", mod_id=mod_id)
        return entry

    def list_files(self, mod_id: str) -> list[dict[str, object]]:
        root = self._editable_mod_root(mod_id)
        records: list[dict[str, object]] = []
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.name == self.METADATA_FILENAME:
                continue
            if "__pycache__" in path.parts or ".git" in path.parts:
                continue
            if not self._is_supported_mod_file(path):
                continue
            records.append({"path": path.relative_to(root).as_posix(), "size": path.stat().st_size})
        return records

    def read_file(self, mod_id: str, relative_path: str) -> str:
        return self._safe_mod_file(mod_id, relative_path, must_exist=True).read_text(encoding="utf-8", errors="ignore")

    def write_file(self, mod_id: str, relative_path: str, content: str) -> None:
        target = self._safe_mod_file(mod_id, relative_path, must_exist=False)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self._refresh_general_scripts(mod_id)
        self.merge.rebuild()

    def delete_file(self, mod_id: str, relative_path: str) -> None:
        target = self._safe_mod_file(mod_id, relative_path, must_exist=True)
        target.unlink()
        self._refresh_general_scripts(mod_id)
        self.merge.rebuild()

    def install(self, mod_id: str) -> InstalledMod:
        if _is_excluded_mod("", str(mod_id)):
            raise RuntimeError("Shizapret is not supported")
        item = next(entry for entry in self.fetch_index() if entry.id == mod_id)
        if self._is_repo_mod_item(item):
            return self._install_repo_mod(item)
        target_dir = self.storage.paths.mods_dir / mod_id
        target_dir.mkdir(parents=True, exist_ok=True)
        payload_path = target_dir / "payload.json"
        if not payload_path.exists():
            self.storage.write_json(
                payload_path,
                {
                    "rules": [f"{mod_id}-rule"],
                    "metadata": {"installed_from": item.source_url},
                },
            )

        installed = self.list_installed()
        existing = next((entry for entry in installed if entry.id == mod_id), None)
        if existing:
            existing.version = item.version
            existing.path = str(target_dir)
            result = existing
        else:
            result = InstalledMod(id=mod_id, version=item.version, path=str(target_dir), enabled=False)
            installed.append(result)

        self.storage.write_json(self._installed_path, [asdict(entry) for entry in installed])
        self.logging.log("info", "Mod installed", mod_id=mod_id, version=item.version)
        return result

    @staticmethod
    def _is_repo_mod_source_url(source_url: object) -> bool:
        source = str(source_url or "").strip().rstrip("/")
        root = _MODS_REPO_URL.rstrip("/")
        return bool(source) and (source == root or source.startswith(root + "/"))

    def _is_repo_mod_item(self, item: ModIndexItem) -> bool:
        return self._is_repo_mod_source_url(item.source_url)

    def _embedded_catalog_entries(self) -> dict[str, dict]:
        cached = getattr(self, "_embedded_catalog_cache", None)
        if isinstance(cached, dict):
            return cached
        entries: dict[str, dict] = {}
        try:
            from zapret_zen.services import core_bridge

            payload = core_bridge.mods_catalog_json()
            data = json.loads(payload) if isinstance(payload, str) and payload.strip() else payload
            if isinstance(data, dict) and isinstance(data.get("mods"), list):
                for mod in data.get("mods") or []:
                    if not isinstance(mod, dict):
                        continue
                    mod_id = str(mod.get("id") or "").strip()
                    if mod_id:
                        entries[mod_id] = dict(mod)
        except Exception:
            entries = {}
        self._embedded_catalog_cache = entries
        return entries

    def _cached_mods_index_entries(self) -> dict[str, dict]:
        try:
            raw = self.storage.read_json(self.storage.paths.cache_dir / "mods_index.json", default=[]) or []
        except Exception:
            raw = []
        entries: dict[str, dict] = {}
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                mod_id = str(item.get("id") or "").strip()
                if mod_id:
                    entries[mod_id] = item
        return entries

    @staticmethod
    def _version_tuple(value: object) -> tuple[int, ...]:
        numbers = [int(item) for item in re.findall(r"\d+", str(value or ""))]
        if not numbers:
            return ()
        padded = numbers[:4] + [0] * max(0, 4 - len(numbers[:4]))
        return tuple(padded)

    def _catalog_version_newer(self, latest: object, installed: object) -> bool:
        latest_text = str(latest or "").strip()
        if not latest_text:
            return False
        return self._version_tuple(latest_text) > self._version_tuple(installed)

    def _catalog_candidate_item(self, mod_id: str) -> ModIndexItem | None:
        embedded = self._embedded_catalog_entries().get(mod_id)
        cached = self._cached_mods_index_entries().get(mod_id)
        candidate: dict | None = None
        if embedded is not None and cached is not None:
            if self._catalog_version_newer(cached.get("version"), embedded.get("version")):
                candidate = dict(cached)
            else:
                candidate = dict(embedded)
        elif embedded is not None:
            candidate = dict(embedded)
        elif cached is not None:
            candidate = dict(cached)
        if candidate is None:
            return None
        source_url = str(candidate.get("source_url") or "").strip() or _MODS_REPO_URL
        return ModIndexItem(
            id=str(candidate.get("id") or mod_id).strip() or mod_id,
            name=str(candidate.get("name") or mod_id),
            description=str(candidate.get("description") or ""),
            author=str(candidate.get("author") or self.UNKNOWN_AUTHOR),
            version=str(candidate.get("version") or ""),
            source_url=source_url,
            category=str(candidate.get("category") or "general"),
            changelog=str(candidate.get("changelog") or ""),
        )

    def _installed_manifest_version(self, entry: InstalledMod) -> str:
        try:
            meta_path = Path(entry.path) / self.METADATA_FILENAME
            meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        except Exception:
            return ""
        if not isinstance(meta, dict):
            return ""
        return str(meta.get("version") or "").strip()

    def _sync_catalog_mod_metadata(
        self,
        entry: InstalledMod,
        candidate: ModIndexItem,
    ) -> InstalledMod | None:
        target_dir = Path(entry.path)
        if not target_dir.is_dir():
            return None
        try:
            meta_path = target_dir / self.METADATA_FILENAME
            meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        except Exception:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        general_scripts = sorted(script.name for script in _general_scripts(target_dir))
        updated = InstalledMod(
            id=entry.id,
            version=str(candidate.version or entry.version),
            path=str(target_dir),
            name=str(meta.get("name") or candidate.name or entry.name or entry.id),
            author=str(meta.get("author") or candidate.author or entry.author or self.UNKNOWN_AUTHOR),
            description=str(meta.get("description") or candidate.description or entry.description),
            source_url=str(meta.get("source_url") or entry.source_url or candidate.source_url or _MODS_REPO_URL),
            enabled=entry.enabled,
            source_type=entry.source_type or "zapret_bundle",
            general_scripts=general_scripts,
            emoji=entry.emoji,
            installed_at=datetime.utcnow().isoformat(),
        )
        installed = self.list_installed()
        new_list: list[InstalledMod] = []
        replaced = False
        for item in installed:
            if item.id == entry.id:
                new_list.append(updated)
                replaced = True
            else:
                new_list.append(item)
        if not replaced:
            new_list.insert(0, updated)
        self.storage.write_json(self._installed_path, [asdict(item) for item in new_list])
        enabled_ids = {item.id for item in new_list if item.enabled}
        self.settings.update(enabled_mod_ids=sorted(enabled_ids))
        self.merge.rebuild()
        self.apply_declared_settings(updated.id)
        return updated

    def _update_catalog_mod(self, entry: InstalledMod) -> dict[str, object]:
        old_version = str(entry.version or "")
        candidate = self._catalog_candidate_item(entry.id)
        if candidate is None:
            return {"id": entry.id, "old_version": old_version, "new_version": "", "updated": False, "error": "catalog-entry-missing"}
        new_version = str(candidate.version or "")
        if not self._catalog_version_newer(new_version, old_version):
            return {"id": entry.id, "old_version": old_version, "new_version": new_version, "updated": False, "error": "already-current"}
        manifest_version = self._installed_manifest_version(entry)
        if manifest_version and not self._catalog_version_newer(new_version, manifest_version):
            updated = self._sync_catalog_mod_metadata(entry, candidate)
            if updated is None:
                return {"id": entry.id, "old_version": old_version, "new_version": new_version, "updated": False, "error": "update-failed"}
            return {"id": entry.id, "old_version": old_version, "new_version": new_version, "updated": True}
        try:
            updated = self._install_repo_mod(candidate)
            self.merge.rebuild()
            self.apply_declared_settings(updated.id)
        except Exception as error:
            self.logging.log("warning", "Catalog mod update failed", mod_id=entry.id, error=str(error))
            return {"id": entry.id, "old_version": old_version, "new_version": new_version, "updated": False, "error": "update-failed"}
        return {"id": entry.id, "old_version": old_version, "new_version": str(updated.version or new_version), "updated": True}

    def _install_repo_mod(self, item: ModIndexItem) -> InstalledMod:
        data = self._repo_catalog_entry(item.id)
        folder = str(data.get("dir", "") or "").strip() or item.id
        file_base = self._select_repo_file_base()
        if not file_base:
            raise RuntimeError(f"Zapret-Mods sources are unreachable ({item.id})")
        files = [rel for rel in self._repo_folder_files(folder) if rel != "mod.json"]
        target_dir = self.storage.paths.mods_dir / item.id
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        target_dir.mkdir(parents=True, exist_ok=True)
        downloaded = 0
        for rel in files:
            destination = target_dir / rel
            try:
                payload = self.github.github_bytes(f"{file_base}/{folder}/{rel}", timeout=40, purpose="zapret-mod-download")
            except Exception as error:
                self.logging.log("warning", "Zapret-Mods file download failed", mod_id=item.id, path=rel, error=str(error))
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(payload)
            self._strip_zone_identifier(destination)
            downloaded += 1
        meta_path = target_dir / "mod.json"
        if not meta_path.is_file():
            try:
                mod_meta = self._repo_mod_metadata(file_base, folder)
            except Exception:
                mod_meta = {}
            if isinstance(mod_meta, dict) and mod_meta:
                (target_dir / "mod.json").write_text(json.dumps(mod_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        if downloaded == 0:
            raise RuntimeError("No mod files could be downloaded")
        general_scripts = sorted(
            script.name for script in _general_scripts(target_dir)
        )
        lists_present = (target_dir / "lists").is_dir() and any((target_dir / "lists").iterdir())
        if not general_scripts and not lists_present:
            raise RuntimeError("Downloaded mod bundle has no compatible files")
        emoji = str(data.get("emoji", "") or "").strip()
        installed = self.list_installed()
        existing = next((entry for entry in installed if entry.id == item.id), None)
        if existing is not None:
            existing.version = item.version or existing.version
            existing.path = str(target_dir)
            existing.name = item.name or existing.name
            existing.author = item.author or existing.author
            existing.description = item.description or existing.description
            existing.source_url = item.source_url or existing.source_url or _MODS_REPO_URL
            existing.general_scripts = general_scripts
            existing.emoji = emoji or existing.emoji
            existing.installed_at = datetime.utcnow().isoformat()
            result = existing
        else:
            result = InstalledMod(
                id=item.id,
                version=item.version or datetime.utcnow().strftime("%Y.%m.%d"),
                path=str(target_dir),
                name=item.name or item.id,
                author=item.author or self.UNKNOWN_AUTHOR,
                description=item.description or "",
                source_url=item.source_url or _MODS_REPO_URL,
                enabled=False,
                source_type="zapret_bundle",
                general_scripts=general_scripts,
                emoji=emoji,
            )
            installed.append(result)
        self.storage.write_json(self._installed_path, [asdict(entry) for entry in installed])
        self.logging.log("info", "Zapret-Mods bundle installed", mod_id=item.id, folder=folder, files=downloaded)
        return result

    def set_enabled(self, mod_id: str, enabled: bool) -> InstalledMod:
        installed = self.list_installed()
        entry = next(item for item in installed if item.id == mod_id)
        entry.enabled = enabled
        self.storage.write_json(self._installed_path, [asdict(item) for item in installed])
        enabled_ids = {item.id for item in installed if item.enabled}
        self.settings.update(enabled_mod_ids=sorted(enabled_ids))
        self.merge.rebuild()
        if enabled:
            self.apply_declared_settings(mod_id)
        self.logging.log("info", "Mod state changed", mod_id=mod_id, enabled=enabled)
        return entry

    def read_declared_settings(self, mod_id: str) -> dict[str, object]:
        entry = next((item for item in self.list_installed() if item.id == mod_id), None)
        if entry is None:
            return {}
        meta_path = Path(entry.path) / self.METADATA_FILENAME
        if not meta_path.is_file():
            return {}
        try:
            metadata = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}
        raw = metadata.get("settings") if isinstance(metadata, dict) else None
        if not isinstance(raw, dict):
            return {}
        result: dict[str, object] = {}
        for raw_key, raw_value in raw.items():
            key = str(raw_key).strip()
            key = _MOD_SETTING_ALIASES.get(key, key)
            normalized = _normalize_mod_setting(key, raw_value)
            if normalized is None:
                reason = "unknown" if key not in MOD_SETTING_KEYS else "rejected"
                self.logging.log("warning", f"Mod setting {reason}", mod_id=mod_id, key=key)
                continue
            result[key] = normalized
        return result

    def _migrate_legacy_isolated_profiles(self) -> None:
        """Migrate old profile-scoped mod settings into ``mod_settings.json``.

        Legacy versions created a profile per mod from ``mod.json`` with
        ``isolated_profile: true`` and stored the mod settings inside
        ``profiles.json``. Keep ``profiles.json`` intact (with a backup), but
        move the isolated values into the mod-scoped store so routing/settings
        no longer depend on the removed profile system.
        """
        profiles_path = self.storage.paths.data_dir / "profiles.json"
        if not profiles_path.is_file():
            return
        profiles = self.storage.read_json(profiles_path, default=[]) or []
        if not isinstance(profiles, list):
            return
        mod_by_name: dict[str, str] = {}
        for mod in self.list_installed():
            mod_id = str(mod.id)
            name = str(getattr(mod, "name", "") or mod_id).strip()
            mod_by_name[name] = mod_id
            meta_path = Path(mod.path) / self.METADATA_FILENAME
            if not meta_path.is_file():
                continue
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(meta, dict) and meta.get("isolated_profile"):
                meta_name = str(meta.get("name", mod_id) or mod_id).strip()
                if meta_name:
                    mod_by_name[meta_name] = mod_id
        migrated: dict[str, dict[str, object]] = {}
        for profile in profiles:
            if not isinstance(profile, dict):
                continue
            name = str(profile.get("name", "") or "").strip()
            mod_id = mod_by_name.get(name) or str(profile.get("mod_id", "") or "").strip()
            if not mod_id:
                continue
            snapshot = profile.get("settings_snapshot")
            if not isinstance(snapshot, dict):
                continue
            values: dict[str, object] = {}
            for key in ("zapret_ipset_mode", "zapret_game_filter_mode", "zapret_udp_exclude_ports"):
                if key in snapshot:
                    normalized = _normalize_mod_setting(key, snapshot.get(key))
                    if normalized is not None:
                        values[key] = normalized
            if values:
                migrated.setdefault(mod_id, {}).update(values)
        if not migrated:
            return
        store_path = self._mod_settings_path()
        store = self.storage.read_json(store_path, default={}) or {}
        if not isinstance(store, dict):
            store = {}
        changed = False
        for mod_id, values in migrated.items():
            existing = store.get(mod_id) if isinstance(store.get(mod_id), dict) else {}
            merged = dict(existing)
            merged.update(values)
            if merged != existing:
                store[mod_id] = merged
                changed = True
        if changed:
            self.storage.write_json(store_path, store)
            try:
                self.storage.create_backup(profiles_path, "legacy-mod-profiles")
            except Exception:
                pass
            self.logging.log(
                "info",
                "Migrated legacy isolated mod profiles",
                mods=sorted(migrated),
            )

    def _mod_settings_path(self) -> Path:
        return self.storage.paths.data_dir / "mod_settings.json"

    def apply_declared_settings(self, mod_id: str) -> bool:
        overrides = self.read_declared_settings(mod_id)
        if not overrides:
            return False
        path = self._mod_settings_path()
        data = self.storage.read_json(path, default={}) or {}
        if not isinstance(data, dict):
            data = {}
        data[str(mod_id)] = dict(overrides)
        self.storage.write_json(path, data)
        self.logging.log(
            "info",
            "Mod settings stored in isolated scope",
            mod_id=mod_id,
            keys=sorted(overrides),
        )
        return True

    def remove(self, mod_id: str) -> None:
        installed = [item for item in self.list_installed() if item.id != mod_id]
        self.storage.write_json(self._installed_path, [asdict(item) for item in installed])
        settings_path = self._mod_settings_path()
        if settings_path.exists():
            data = self.storage.read_json(settings_path, default={}) or {}
            if isinstance(data, dict) and mod_id in data:
                data.pop(mod_id, None)
                self.storage.write_json(settings_path, data)
        target_dir = self.storage.paths.mods_dir / mod_id
        if target_dir.exists():
            self.storage.create_backup(target_dir, "pre-remove-mod")
            shutil.rmtree(target_dir)
        self.merge.rebuild()
        self.logging.log("info", "Mod removed", mod_id=mod_id)

    def _github_repo_for_mod(self, mod: InstalledMod) -> tuple[str, str, str] | None:
        """Вернуть (owner, repo, api_url) для мода, если его source_url — независимый
        GitHub-репозиторий, пригодный для авто-обновления, иначе None."""
        url = str(mod.source_url or "").strip()
        if not url or url.startswith("bundled://"):
            return None
        try:
            owner, repo, api_url = self._normalize_github_repo(url)
        except ValueError:
            return None
        if (owner.lower(), repo.lower()) in _EXCLUDED_MOD_GITHUB_REPOS:
            return None
        return owner, repo, api_url

    def _latest_release_for_repo(self, owner: str, repo: str) -> tuple[object | None, str | None]:
        """Скачать список релизов репозитория (с кэшем на один проход) и вернуть
        (releases[0], причину ошибки/пропуска). Ошибки не пробрасываются."""
        cache_key = f"{owner.lower()}/{repo.lower()}"
        if cache_key not in self._release_cache:
            try:
                payload = self.github.github_json(
                    _GITHUB_RELEASES_URL.format(owner=owner, repo=repo),
                    timeout=20,
                    purpose="zapret-mod-releases",
                    retry=False,
                )
                self._release_cache[cache_key] = payload if isinstance(payload, list) else []
            except Exception as error:
                self.logging.log("warning", "Mod releases check failed", repo=cache_key, error=str(error))
                return None, f"release-fetch-failed:{type(error).__name__}"
        releases = self._release_cache[cache_key]
        if not releases:
            return None, "no-releases"
        first = releases[0]
        if not isinstance(first, dict):
            return None, "invalid-release"
        return first, None

    def check_mod_updates(self) -> list[dict]:
        """Тихая проверка доступности обновлений установленных модов.

        Для каждого установленного мода с независимым GitHub-источником опрашивает
        релизы репозитория (с кэшем на один проход) и сравнивает ``published_at``
        последнего релиза с ``installed_at`` мода. Отдаёт список записей вида
        ``{id, source_url, installed_at, latest_published_at, has_update, skip_reason?}``.
        Ошибки сети/парсинга не роняют проход — такие моды помечаются skip_reason.
        """
        results: list[dict] = []
        for mod in self.list_installed():
            entry: dict[str, object] = {
                "id": mod.id,
                "source_url": mod.source_url,
                "installed_at": mod.installed_at,
                "latest_published_at": None,
                "has_update": False,
            }
            if self._is_repo_mod_source_url(mod.source_url):
                candidate = self._catalog_candidate_item(mod.id)
                if candidate is None:
                    entry["skip_reason"] = "catalog-entry-missing"
                else:
                    entry["catalog_version"] = candidate.version
                    entry["has_update"] = self._catalog_version_newer(candidate.version, mod.version)
                results.append(entry)
                continue
            source = self._github_repo_for_mod(mod)
            if source is None:
                entry["skip_reason"] = "no-independent-github-source"
                results.append(entry)
                continue
            owner, repo, _api_url = source
            release, reason = self._latest_release_for_repo(owner, repo)
            if reason is not None:
                entry["skip_reason"] = reason
                results.append(entry)
                continue
            published = _parse_github_datetime(release.get("published_at") if isinstance(release, dict) else None)
            installed = _parse_github_datetime(mod.installed_at)
            if published is None or installed is None:
                entry["skip_reason"] = "date-parse"
                if published is not None:
                    entry["latest_published_at"] = published.isoformat()
                results.append(entry)
                continue
            entry["latest_published_at"] = published.isoformat()
            if published > installed:
                entry["has_update"] = True
            results.append(entry)
        return results

    def _update_mod_zipball(self, mod_id: str, owner: str, repo: str) -> InstalledMod | None:
        """Скачать свежий zipball репозитория и переустановить мод in-place."""
        try:
            repo_info = self.github.github_json(
                f"https://api.github.com/repos/{owner}/{repo}",
                timeout=20,
                purpose="zapret-mod-update-metadata",
                retry=False,
            )
            if not isinstance(repo_info, dict):
                raise ValueError("GitHub repository metadata is invalid.")
            zip_url = str(repo_info.get("zipball_url") or "").strip()
            if not zip_url:
                raise ValueError("GitHub repository metadata does not contain a zipball URL.")
        except Exception as error:
            self.logging.log("warning", "Mod update metadata fetch failed", mod_id=mod_id, repo=f"{owner}/{repo}", error=str(error))
            return None

        installed = self.list_installed()
        entry = next((item for item in installed if item.id == mod_id), None)
        if entry is None:
            return None
        target_dir = Path(entry.path)
        if not target_dir.exists():
            self.logging.log("warning", "Mod update target dir missing", mod_id=mod_id, path=str(target_dir))
            return None
        self.storage.create_backup(target_dir, "pre-update-mod")

        with tempfile.TemporaryDirectory(prefix="zapret_zen_github_update_") as temp_dir:
            zip_path = Path(temp_dir) / f"{repo}.zip"
            try:
                self.github.github_download(zip_url, zip_path, timeout=30, purpose="github-mod-update-download")
            except Exception as error:
                self.logging.log(
                    "warning", "Mod update download failed, backup kept", mod_id=mod_id, repo=f"{owner}/{repo}", error=str(error)
                )
                return None
            unstaged = Path(temp_dir) / "unzipped"
            unstaged.mkdir(parents=True, exist_ok=True)
            try:
                self._extract_zip_filtered(zip_path, unstaged)
                return self._reimport_bundle_in_place(entry, unstaged, repo, repo)
            except Exception as error:
                self.logging.log("warning", "Mod update import failed, backup kept", mod_id=mod_id, error=str(error))
                return None

    def _reimport_bundle_in_place(
        self,
        existing: InstalledMod,
        staged_root: Path,
        repo_name: str,
        repo_url: str,
    ) -> InstalledMod:
        """Переустановить мод из staged_root в существующую директорию/запись.

        Зеркалит логику ``_import_staged_bundle``, но пишет в тот же id/путь и
        обновляет запись вместо создания новой: сохраняет enable-состояние,
        перечитывает mod.json, пересобирает merge и применяет объявленные настройки.
        """
        metadata = self._read_staged_metadata(staged_root)
        if metadata:
            core = str(metadata.get("core", "zapret2") or "").strip().lower()
            if core not in self.SUPPORTED_MOD_CORES:
                raise ValueError(f"Модификация собрана для ядра {core!r}, а приложение работает на zapret2 ({platform.ENGINE_EXE}).")
        general_sources, list_sources, bin_sources, utils_sources, lua_sources = self._collect_import_candidates(staged_root)
        general_scripts = self._dedupe_general_names(sorted(general_sources))
        if not general_scripts and not list_sources:
            raise ValueError("Не найдено ни одного совместимого general-файла или списка. Добавьте .bat/.conf-конфиг или .txt-листы Zapret.")

        target_dir = Path(existing.path)
        self._materialize_mod_bundle(
            target_dir=target_dir,
            general_sources={name: general_sources[name] for name in general_scripts if name in general_sources},
            list_sources=list_sources,
            bin_sources=bin_sources,
            utils_sources=utils_sources,
            lua_sources=lua_sources,
        )

        name = str(metadata.get("name") or existing.name or repo_name).strip() or repo_name
        author = str(metadata.get("author") or existing.author or self.UNKNOWN_AUTHOR).strip() or self.UNKNOWN_AUTHOR
        description = str(metadata.get("description") or existing.description or self._build_bundle_description(general_scripts, list_sources)).strip()
        source_url = str(metadata.get("source_url") or existing.source_url or repo_url).strip()
        version = str(metadata.get("version") or datetime.utcnow().strftime("%Y.%m.%d")).strip()
        now_iso = datetime.utcnow().isoformat()

        updated = InstalledMod(
            id=existing.id,
            version=version,
            path=str(target_dir),
            name=name,
            author=author,
            description=description,
            source_url=source_url,
            enabled=existing.enabled,
            source_type=existing.source_type or "zapret_bundle",
            general_scripts=general_scripts,
            emoji=existing.emoji,
            installed_at=now_iso,
        )

        installed = self.list_installed()
        replaced = False
        new_list: list[InstalledMod] = []
        for item in installed:
            if item.id == existing.id:
                new_list.append(updated)
                replaced = True
            else:
                new_list.append(item)
        if not replaced:
            new_list.insert(0, updated)
        self.storage.write_json(self._installed_path, [asdict(item) for item in new_list])
        self._write_mod_metadata_file(updated, metadata)

        enabled_ids = {item.id for item in new_list if item.enabled}
        self.settings.update(enabled_mod_ids=sorted(enabled_ids))
        self.merge.rebuild()
        self.apply_declared_settings(updated.id)
        self.logging.log("info", "Zapret bundle updated in place", mod_id=updated.id, version=version, source=source_url)
        return updated

    def update_mod(self, mod_id: str) -> dict[str, object]:
        """Тихое обновление установленного мода из его GitHub-репозитория.

        Возвращает ``{id, old_version, new_version, updated}`` (updated=False и
        error в случае, если мод нельзя обновить). Безопасен для вызова отдельно.
        """
        installed = {item.id: item for item in self.list_installed()}
        entry = installed.get(mod_id)
        if entry is None:
            return {"id": mod_id, "old_version": "", "new_version": "", "updated": False, "error": "mod-not-found"}
        if self._is_repo_mod_source_url(entry.source_url):
            return self._update_catalog_mod(entry)
        source = self._github_repo_for_mod(entry)
        if source is None:
            return {"id": mod_id, "old_version": entry.version, "new_version": "", "updated": False, "error": "no-independent-github-source"}
        owner, repo, _api = source
        release, reason = self._latest_release_for_repo(owner, repo)
        if reason is not None or not isinstance(release, dict):
            return {"id": mod_id, "old_version": entry.version, "new_version": "", "updated": False, "error": reason or "no-release"}
        published = _parse_github_datetime(release.get("published_at"))
        installed_dt = _parse_github_datetime(entry.installed_at)
        if published is None or installed_dt is None:
            return {"id": mod_id, "old_version": entry.version, "new_version": "", "updated": False, "error": "date-parse"}
        new_version = str(release.get("tag_name") or release.get("name") or entry.version or "").strip()
        if not (published > installed_dt):
            return {"id": mod_id, "old_version": entry.version, "new_version": new_version, "updated": False, "error": "already-current"}
        updated = self._update_mod_zipball(mod_id, owner, repo)
        if updated is None:
            return {"id": mod_id, "old_version": entry.version, "new_version": new_version, "updated": False, "error": "update-failed"}
        return {"id": mod_id, "old_version": entry.version, "new_version": new_version, "updated": True}

    def apply_silent_mod_updates(self) -> list[dict]:
        """Один проход: проверить обновления всех модов и применить те, что есть.

        Возвращает по-модный результат проверки с вложенными исходами обновления.
        Не показывает диалоги; ошибки отдельных модов не останавливают проход.
        """
        outcomes: list[dict] = []
        for check in self.check_mod_updates():
            result: dict[str, object] = dict(check)
            if check.get("has_update"):
                result["update"] = self.update_mod(str(check["id"]))
            else:
                result["update"] = None
            outcomes.append(result)
        return outcomes

    def export_mod(self, mod_id: str, target_dir: str) -> Path:
        entry = next(item for item in self.list_installed() if item.id == mod_id)
        source_dir = Path(entry.path)
        if not source_dir.exists():
            raise FileNotFoundError(f"Modification path not found: {source_dir}")
        destination = Path(target_dir)
        if destination.suffix.lower() == ".zip":
            destination.parent.mkdir(parents=True, exist_ok=True)
            zip_path = destination
        else:
            destination.mkdir(parents=True, exist_ok=True)
            zip_path = destination / f"{entry.id}-{entry.version or __version__}.zip"
        if zip_path.exists():
            zip_path.unlink()
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for path in source_dir.rglob("*"):
                if path.name == "__pycache__" or ".git" in path.parts:
                    continue
                if path.is_dir():
                    continue
                if path.name == self.METADATA_FILENAME:
                    continue
                if not self._is_supported_mod_file(path):
                    continue
                archive.write(path, path.relative_to(source_dir))
            archive.writestr(self.METADATA_FILENAME, self._metadata_json(entry))
        self.logging.log("info", "Mod exported", mod_id=mod_id, target=str(zip_path))
        return zip_path

    def import_from_path(self, source_path: str) -> InstalledMod:
        return self.import_from_paths([source_path])

    def import_from_paths(self, source_paths: list[str], suggested_name: str | None = None) -> InstalledMod:
        valid_sources = [Path(item) for item in source_paths if item]
        if not valid_sources:
            raise ValueError("Nothing was selected for import.")

        for source in valid_sources:
            if not source.exists():
                raise FileNotFoundError(f"Path not found: {source}")

        with tempfile.TemporaryDirectory(prefix="zapret_zen_mod_") as temp_dir:
            staged_root = Path(temp_dir) / "staged"
            staged_root.mkdir(parents=True, exist_ok=True)
            for source in valid_sources:
                self._stage_source_for_import(source, staged_root)

            fallback_name = suggested_name or next((item.stem if item.is_file() else item.name for item in valid_sources), "mod")
            return self._import_staged_bundle(staged_root, suggested_name=fallback_name)

    def import_from_github(self, repo_url: str) -> InstalledMod:
        owner, repo, api_url = self._normalize_github_repo(repo_url)
        if owner.lower() == "flowseal" and repo.lower() == "zapret-discord-youtube":
            raise ValueError("Оригинальный репозиторий Flowseal уже встроен в приложение и не может быть добавлен как модификация.")

        self.logging.log("info", "GitHub mod import started", repo=repo, owner=owner)
        repo_info = self.github.github_json(api_url, timeout=15, purpose="github-mod-metadata")
        if not isinstance(repo_info, dict):
            raise ValueError("GitHub repository metadata is invalid.")

        zip_url = str(repo_info.get("zipball_url") or "").strip()
        repo_name = str(repo_info.get("name") or repo).strip() or repo
        description = str(repo_info.get("description") or "").strip()
        author = str((repo_info.get("owner") or {}).get("login") or owner).strip() or owner
        if not zip_url:
            raise ValueError("GitHub repository metadata does not contain a zipball URL.")

        with tempfile.TemporaryDirectory(prefix="zapret_zen_github_") as temp_dir:
            zip_path = Path(temp_dir) / f"{repo_name}.zip"
            self.github.github_download(zip_url, zip_path, timeout=30, purpose="github-mod-download")
            return self._import_from_github_zip(zip_path, repo_name, author, description, repo_url)

    def _import_from_github_zip(
        self,
        zip_path: Path,
        repo_name: str,
        author: str,
        description: str,
        repo_url: str,
    ) -> InstalledMod:
        with tempfile.TemporaryDirectory(prefix="zapret_zen_github_unzip_") as temp_dir:
            temp_root = Path(temp_dir) / "unzipped"
            temp_root.mkdir(parents=True, exist_ok=True)
            self._extract_zip_filtered(zip_path, temp_root)
            entry = self._import_staged_bundle(
                temp_root,
                suggested_name=repo_name,
                display_name=repo_name,
                author=author,
                description=description,
                source_url=repo_url,
            )
        return entry

    def _import_staged_bundle(
        self,
        staged_root: Path,
        *,
        suggested_name: str,
        display_name: str | None = None,
        author: str = UNKNOWN_AUTHOR,
        description: str = "",
        source_url: str = "",
    ) -> InstalledMod:
        metadata = self._read_staged_metadata(staged_root)
        if metadata:
            core = str(metadata.get("core", "zapret2") or "").strip().lower()
            if core not in self.SUPPORTED_MOD_CORES:
                raise ValueError(
                    f"Модификация собрана для ядра {core!r}, а приложение работает на zapret2 "
                    f"({platform.ENGINE_EXE}). Нужен манифест с \"core\": \"zapret2\" "
                    "и стратегии без --dpi-desync."
                )
            suggested_name = str(metadata.get("name") or suggested_name)
            display_name = str(metadata.get("name") or display_name or suggested_name)
            author = str(metadata.get("author") or author or self.UNKNOWN_AUTHOR)
            description = str(metadata.get("description") or description)
            source_url = str(metadata.get("source_url") or source_url)
        general_sources, list_sources, bin_sources, utils_sources, lua_sources = self._collect_import_candidates(staged_root)
        general_scripts = self._dedupe_general_names(sorted(general_sources))
        if not general_scripts and not list_sources:
            raise ValueError(
                "Не найдено ни одного совместимого general-файла или списка. Добавьте .bat-конфиг или .txt-листы Zapret."
            )

        mod_id = self._unique_mod_id(suggested_name)
        target_dir = self.storage.paths.mods_dir / mod_id
        self._materialize_mod_bundle(
            target_dir=target_dir,
            general_sources={name: general_sources[name] for name in general_scripts if name in general_sources},
            list_sources=list_sources,
            bin_sources=bin_sources,
            utils_sources=utils_sources,
            lua_sources=lua_sources,
        )

        installed = self.list_installed()
        entry = InstalledMod(
            id=mod_id,
            version=str(metadata.get("version") or datetime.utcnow().strftime("%Y.%m.%d")) if metadata else datetime.utcnow().strftime("%Y.%m.%d"),
            path=str(target_dir),
            name=display_name or suggested_name,
            author=author or self.UNKNOWN_AUTHOR,
            description=description or self._build_bundle_description(general_scripts, list_sources),
            source_url=source_url,
            enabled=True,
            source_type="zapret_bundle",
            general_scripts=general_scripts,
            emoji=random.choice(self._EMOJI_CHOICES),
        )
        installed.insert(0, entry)
        self.storage.write_json(self._installed_path, [asdict(item) for item in installed])
        self._write_mod_metadata_file(entry, metadata)

        enabled_ids = {item.id for item in installed if item.enabled}
        self.settings.update(enabled_mod_ids=sorted(enabled_ids))
        self.merge.rebuild()
        self.apply_declared_settings(entry.id)
        self.logging.log("info", "Zapret bundle imported", mod_id=mod_id, path=str(target_dir), generals=general_scripts, source=source_url or "local")
        return entry

    def _build_bundle_description(self, general_scripts: list[str], list_sources: dict[str, list[Path]]) -> str:
        parts: list[str] = []
        if general_scripts:
            parts.append(f"General: {len(general_scripts)}")
        if list_sources:
            parts.append(f"Lists: {len(list_sources)}")
        return " | ".join(parts)

    def _metadata_json(self, entry: InstalledMod, extra: dict[str, object] | None = None) -> str:
        payload = {
            "schema": "zapret-zen-mod-v1",
            "id": entry.id,
            "name": entry.name or entry.id,
            "description": entry.description,
            "author": entry.author or self.UNKNOWN_AUTHOR,
            "version": entry.version,
            "source_url": entry.source_url,
            "source_type": entry.source_type,
            "emoji": entry.emoji,
        }
        if isinstance(extra, dict):
            for key, value in extra.items():
                if key in payload or key in {"schema", "id"}:
                    continue
                payload[key] = value
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def _write_mod_metadata_file(self, entry: InstalledMod, extra: dict[str, object] | None = None) -> None:
        root = Path(entry.path)
        if not root.exists():
            return
        (root / self.METADATA_FILENAME).write_text(self._metadata_json(entry, extra), encoding="utf-8")

    def _read_staged_metadata(self, root: Path) -> dict[str, object]:
        for candidate in root.rglob(self.METADATA_FILENAME):
            if not candidate.is_file():
                continue
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8"))
                return payload if isinstance(payload, dict) else {}
            except Exception:
                return {}
        return {}

    def _editable_mod_root(self, mod_id: str) -> Path:
        entry = next(item for item in self.list_installed() if item.id == mod_id)
        root = Path(entry.path)
        if not root.exists():
            raise FileNotFoundError(f"Modification path not found: {root}")
        return root

    @staticmethod
    def _strip_zone_identifier(path: Path) -> None:
        if sys.platform != "win32":
            return
        try:
            kernel32 = ctypes.windll.kernel32
            target = str(path) + ":Zone.Identifier"
            kernel32.DeleteFileW(target)
        except Exception:
            pass

    def _safe_mod_file(self, mod_id: str, relative_path: str, *, must_exist: bool) -> Path:
        root = self._editable_mod_root(mod_id).resolve()
        rel = str(relative_path or "").strip().replace("\\", "/")
        if not self._is_supported_mod_path(rel):
            raise ValueError("Modification files can only be .txt, .conf, .bat, .lua or .json.")
        if not rel or rel.startswith("/") or ".." in Path(rel).parts:
            raise ValueError("Invalid modification file path.")
        target = (root / rel).resolve()
        if root not in target.parents and target != root:
            raise ValueError("Modification file path escapes the mod folder.")
        if must_exist and not target.exists():
            raise FileNotFoundError(f"Modification file not found: {rel}")
        return target

    def _refresh_general_scripts(self, mod_id: str) -> None:
        installed = self.list_installed()
        entry = next(item for item in installed if item.id == mod_id)
        root = Path(entry.path)
        entry.general_scripts = sorted(
            script.name for script in _general_scripts(root)
        )
        self.storage.write_json(self._installed_path, [asdict(item) for item in installed])

    def _materialize_mod_bundle(
        self,
        *,
        target_dir: Path,
        general_sources: dict[str, Path],
        list_sources: dict[str, list[Path]],
        bin_sources: dict[str, Path],
        utils_sources: dict[str, Path],
        lua_sources: dict[str, Path],
    ) -> None:
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        target_dir.mkdir(parents=True, exist_ok=True)

        lists_target = target_dir / "lists"
        utils_target = target_dir / "utils"
        lua_target = target_dir / "lua"
        lists_target.mkdir(parents=True, exist_ok=True)
        utils_target.mkdir(parents=True, exist_ok=True)
        lua_target.mkdir(parents=True, exist_ok=True)

        for name, script in general_sources.items():
            dest = target_dir / name
            shutil.copy2(script, dest)
            self._strip_zone_identifier(dest)

        for name, source in lua_sources.items():
            dest = lua_target / name
            shutil.copy2(source, dest)
            self._strip_zone_identifier(dest)

        for name, source in utils_sources.items():
            dest = utils_target / name
            shutil.copy2(source, dest)
            self._strip_zone_identifier(dest)

        for name, sources in list_sources.items():
            merged: list[str] = []
            seen: set[str] = set()
            for source in sources:
                for raw in source.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = raw.strip()
                    if not line or line in seen:
                        continue
                    seen.add(line)
                    merged.append(line)
            (lists_target / name).write_text("\n".join(merged) + ("\n" if merged else ""), encoding="utf-8")

    def _stage_source_for_import(self, source: Path, staged_root: Path) -> None:
        if source.is_dir():
            target = staged_root / source.name
            if target.exists():
                target = staged_root / f"{source.name}_{datetime.utcnow().strftime('%H%M%S%f')}"
            self._copy_tree_filtered(source, target)
            return

        if source.suffix.lower() == ".zip":
            unpack_dir = staged_root / f"{source.stem}_{datetime.utcnow().strftime('%H%M%S%f')}"
            unpack_dir.mkdir(parents=True, exist_ok=True)
            self._extract_zip_filtered(source, unpack_dir)
            return

        if self._is_supported_mod_file(source):
            shutil.copy2(source, staged_root / source.name)

    def _collect_import_candidates(
        self, root: Path
    ) -> tuple[dict[str, Path], dict[str, list[Path]], dict[str, Path], dict[str, Path], dict[str, Path]]:
        general_sources: dict[str, Path] = {}
        list_sources: dict[str, list[Path]] = {}
        bin_sources: dict[str, Path] = {}
        utils_sources: dict[str, Path] = {}
        lua_sources: dict[str, Path] = {}

        for file_path in root.rglob("*"):
            if not file_path.is_file():
                continue
            if not self._is_supported_mod_file(file_path):
                continue
            lowered = file_path.name.lower()
            suffix = file_path.suffix.lower()
            parent_lower = file_path.parent.name.lower()

            if suffix in {".bat", ".conf"} and not lowered.startswith("service"):
                if lowered not in general_sources:
                    general_sources[file_path.name] = file_path
                continue

            if suffix == ".lua":
                lua_sources.setdefault(file_path.name, file_path)
                continue

            if suffix == ".txt":
                if lowered.startswith(("readme", "license", "changelog")):
                    continue
                if parent_lower == "lists" or lowered.startswith(("list-", "ipset", "hosts")):
                    list_sources.setdefault(file_path.name, []).append(file_path)
                    continue
                if self._looks_like_runtime_list(file_path):
                    list_sources.setdefault(file_path.name, []).append(file_path)
                    continue

            if suffix == ".ps1" or parent_lower == "utils":
                utils_sources.setdefault(file_path.name, file_path)

        return general_sources, list_sources, bin_sources, utils_sources, lua_sources

    def _is_supported_mod_file(self, path: Path) -> bool:
        if path.name == self.METADATA_FILENAME:
            return True
        return path.suffix.lower() in self.ALLOWED_MOD_SUFFIXES

    def _is_supported_mod_path(self, relative_path: str) -> bool:
        path = Path(str(relative_path or "").replace("\\", "/"))
        return path.name != self.METADATA_FILENAME and path.suffix.lower() in self.ALLOWED_MOD_SUFFIXES

    def _copy_tree_filtered(self, source: Path, target: Path) -> None:
        for file_path in source.rglob("*"):
            if not file_path.is_file() or not self._is_supported_mod_file(file_path):
                continue
            if "__pycache__" in file_path.parts or ".git" in file_path.parts:
                continue
            rel = file_path.relative_to(source)
            destination = target / rel
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file_path, destination)

    def _extract_zip_filtered(self, source: Path, target: Path) -> None:
        with zipfile.ZipFile(source, "r") as archive:
            for member in archive.infolist():
                if member.is_dir():
                    continue
                rel = Path(member.filename.replace("\\", "/"))
                if rel.is_absolute() or ".." in rel.parts:
                    continue
                if rel.name != self.METADATA_FILENAME and not self._is_supported_mod_path(rel.as_posix()):
                    continue
                destination = target / rel
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member, "r") as src, destination.open("wb") as dst:
                    shutil.copyfileobj(src, dst)

    def _looks_like_runtime_list(self, file_path: Path) -> bool:
        try:
            sample = file_path.read_text(encoding="utf-8", errors="ignore")[:4096]
        except Exception:
            return False
        if not sample.strip():
            return False
        return any(marker in sample.lower() for marker in (".com", ".gg", ".ru", ".net", "/", ":"))

    def _dedupe_general_names(self, names: list[str]) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for name in names:
            lowered = name.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            result.append(name)
        return result

    def _normalize_github_repo(self, repo_url: str) -> tuple[str, str, str]:
        raw = repo_url.strip()
        if not raw:
            raise ValueError("Ссылка на GitHub пустая.")
        if raw.endswith(".git"):
            raw = raw[:-4]
        parsed = urlparse(raw)
        if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
            raise ValueError("Поддерживаются только обычные ссылки на GitHub-репозитории.")
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 2:
            raise ValueError("Не удалось распознать owner/repo в ссылке GitHub.")
        owner, repo = parts[0], parts[1]
        return owner, repo, f"https://api.github.com/repos/{owner}/{repo}"

    def _detect_zapret_bundle_root(self, root: Path) -> Path:
        if self._looks_like_zapret_bundle(root):
            return root
        for child in root.iterdir():
            if child.is_dir() and self._looks_like_zapret_bundle(child):
                return child
        raise ValueError("Selected source does not look like a zapret bundle (bin/lists not found).")

    def _looks_like_zapret_bundle(self, path: Path) -> bool:
        has_service = any((path / name).exists() for name in ("service.bat", "service.conf"))
        return has_service and (path / "bin").is_dir() and (path / "lists").is_dir()

    def _scan_general_scripts(self, bundle_root: Path, skip_base_duplicates: bool = False) -> list[str]:
        scripts: list[str] = []
        base_names = self._base_general_names() if skip_base_duplicates else set()
        for script in _general_scripts(bundle_root):
            name = script.name.lower()
            if name.startswith("service"):
                continue
            if name in base_names:
                continue
            scripts.append(script.name)
        return sorted(scripts)

    def _base_general_names(self) -> set[str]:
        base_root = self.storage.paths.runtime_dir / platform.RUNTIME_PACK
        names: set[str] = set()
        if not base_root.exists():
            return names
        for script in _general_scripts(base_root):
            lowered = script.name.lower()
            if lowered.startswith("service"):
                continue
            names.add(lowered)
        return names

    def _cleanup_orphaned_installed(self) -> None:
        installed = self.list_installed()
        cleaned = [item for item in installed if Path(item.path).exists()]
        if len(cleaned) != len(installed):
            removed_ids = {item.id for item in installed} - {item.id for item in cleaned}
            self.storage.write_json(self._installed_path, [asdict(item) for item in cleaned])
            for mod_id in removed_ids:
                self.logging.log("info", "Removed orphaned installed mod entry", mod_id=mod_id)

    def _cleanup_installed_duplicate_generals(self) -> None:
        installed = self.list_installed()
        changed = False
        for item in installed:
            if item.source_type != "zapret_bundle":
                continue
            bundle = Path(item.path)
            if not bundle.exists():
                continue
            for f in bundle.rglob("*"):
                if f.is_file():
                    self._strip_zone_identifier(f)
            normalized = sorted(
                {
                    script.name
                    for script in _general_scripts(bundle)
                    if script.is_file() and not script.name.lower().startswith("service")
                }
            )
            if sorted(item.general_scripts) != normalized:
                item.general_scripts = normalized
                changed = True
        if changed:
            self.storage.write_json(self._installed_path, [asdict(item) for item in installed])

    def _unique_mod_id(self, name: str) -> str:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-").lower() or "mod"
        stamp = datetime.utcnow().strftime("%Y%m%d%H%M%S")
        return f"{slug}-{stamp}"
