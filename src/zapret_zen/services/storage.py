from __future__ import annotations

import json
import shutil
import time
from dataclasses import asdict, fields, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from zapret_zen.domain import AppPaths
from zapret_zen.services import platform_compat as platform
from zapret_zen.ui.theme import ensure_theme_files


class StorageManager:
    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths

    def ensure_layout(self) -> None:
        for field_info in fields(self.paths):
            path = getattr(self.paths, field_info.name)
            if not isinstance(path, Path):
                continue
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError:
                # ui_assets/core в системной установке (/usr/lib/zapret-zen)
                # доступны только для чтения — это нормально.
                continue
        self._ensure_sample_files()
        ensure_theme_files(self.paths.themes_dir)

    def _ensure_sample_files(self) -> None:
        components_file = self.paths.data_dir / "components.json"
        zapret_version = self._detect_zapret_version()
        tg_version = self._detect_tgws_version()
        default_components = [
            {
                "id": "zapret",
                "name": "Zapret",
                "description": "РћСЃРЅРѕРІРЅРѕР№ РјРѕРґСѓР»СЊ РѕР±С…РѕРґР° Р±Р»РѕРєРёСЂРѕРІРѕРє РґР»СЏ СЃР°Р№С‚РѕРІ Рё СЃРµСЂРІРёСЃРѕРІ.",
                "version": zapret_version,
                "source": "https://github.com/Flowseal/zapret-discord-youtube",
                "command": [platform.ENGINE_EXE],
                "enabled": True,
                "autostart": False,
            },

            {
                "id": "tg-ws-proxy",
                "name": "Tg-Ws-Proxy",
                "description": "Прокси для Telegram через локальный порт.",
                "version": tg_version,
                "source": "https://github.com/Flowseal/tg-ws-proxy",
                "command": ["tg-ws-proxy-rs"],
                "enabled": True,
                "autostart": False,
            },
            {
                "id": "dns-manager",
                "name": "DNS Manager",
                "description": "Настройка DNS-серверов и выбор DNS-провайдера.",
                "version": "1.3",
                "source": "https://github.com/peshk0v/Zapret-Zen",
                "command": [],
                "enabled": False,
                "autostart": False,
            },
        ]
        existing = self.read_json(components_file, default=[]) or []
        by_id = {item.get("id"): item for item in existing if isinstance(item, dict)}
        normalized_components: list[dict[str, Any]] = []
        for default_item in default_components:
            merged = dict(default_item)
            current = by_id.get(default_item["id"])
            if isinstance(current, dict):
                merged["enabled"] = bool(current.get("enabled", merged["enabled"]))
                merged["autostart"] = bool(current.get("autostart", merged["autostart"]))
            normalized_components.append(merged)
        if existing != normalized_components:
            self.write_json(components_file, normalized_components)

        profiles_file = self.paths.data_dir / "profiles.json"
        if not profiles_file.exists():
            self.write_json(
                profiles_file,
                [
                    {
                        "id": "default",
                        "name": "Default",
                        "description": "Default operational profile",
                        "base_config_path": str(self.paths.default_packs_dir),
                    }
                ],
            )

        settings_file = self.paths.data_dir / "settings.json"
        if not settings_file.exists():
            self.write_json(settings_file, {})

        base_config = self.paths.default_packs_dir / "base_config.json"
        if not base_config.exists():
            self.write_json(
                base_config,
                {
                    "rules": ["base-rule-1", "base-rule-2"],
                    "dns": {"primary": "1.1.1.1", "secondary": "8.8.8.8"},
                },
            )

        readme_hint = self.paths.configs_dir / "README.txt"
        if not readme_hint.exists():
            readme_hint.write_text(
                "This folder contains editable user configuration files for Zapret-Zen.\n",
                encoding="utf-8",
            )

        for filename in ("list-general-user.txt", "list-exclude-user.txt", "ipset-all-user.txt", "ipset-exclude-user.txt"):
            path = self.paths.configs_dir / filename
            if not path.exists():
                path.write_text("", encoding="utf-8")

        self._ensure_icon_assets()

    def _detect_zapret_version(self) -> str:
        runtime_root = self.paths.runtime_dir / platform.RUNTIME_PACK
        service_bat = runtime_root / "service.bat"
        if service_bat.exists():
            try:
                for line in service_bat.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if "LOCAL_VERSION" not in line:
                        continue
                    value = line.split("=", 1)[-1].strip().strip('"').strip()
                    value = value.replace("set", "").replace("LOCAL_VERSION", "").replace("=", "").strip('" ').strip()
                    if value:
                        return value
            except Exception:
                pass
        # zapret-discord-youtube 2.x дополнительно кладёт версию рядом с
        # service.bat — используем её, только если LOCAL_VERSION не найден.
        version_file = runtime_root / ".service" / "version.txt"
        try:
            if version_file.is_file():
                value = version_file.read_text(encoding="utf-8", errors="ignore").strip().lstrip("v")
                if value:
                    return value
        except Exception:
            pass
        return "unknown"

    def _detect_tgws_version(self) -> str:
        pyproject = self.paths.runtime_dir / "tg-ws-proxy" / "pyproject.toml"
        init_py = self.paths.runtime_dir / "tg-ws-proxy" / "proxy" / "__init__.py"
        try:
            if init_py.exists():
                for line in init_py.read_text(encoding="utf-8", errors="ignore").splitlines():
                    stripped = line.strip()
                    if stripped.startswith("__version__") and "=" in stripped:
                        return stripped.split("=", 1)[-1].strip().strip('"').strip("'")
            if pyproject.exists():
                for line in pyproject.read_text(encoding="utf-8", errors="ignore").splitlines():
                    stripped = line.strip()
                    if stripped.startswith("version") and "=" in stripped:
                        return stripped.split("=", 1)[-1].strip().strip('"').strip("'")
        except Exception:
            return "unknown"
        return "unknown"

    def _looks_like_materialized_mod_bundle(self, path: Path) -> bool:
        if not path.exists():
            return False
        has_general = any(
            script.is_file() and not script.name.lower().startswith("service")
            for pattern in ("*.bat", "*.sh", "*.conf")
            for script in path.glob(pattern)
        )
        return has_general and (path / "bin").is_dir() and (path / "lists").is_dir()

    def _looks_like_zapret_bundle(self, path: Path) -> bool:
        return (path / "bin").is_dir() and (path / "lists").is_dir()

    def _copy_filtered_zapret_bundle(self, source_root: Path, target_dir: Path, *, skip_base_duplicates: bool = True) -> None:
        base_general_names = set()
        if skip_base_duplicates:
            # Built-in scripts live in `strategies/`; old trees keep them in
            # the engine pack, so both are consulted.
            sources = [
                self.paths.install_root / "strategies",
                self.paths.runtime_dir / platform.RUNTIME_PACK,
            ]
            for root in sources:
                if not root.is_dir():
                    continue
                for item in (*root.glob("*.bat"), *root.glob("*/*.bat")):
                    name = item.name.lower()
                    if not name.startswith("service"):
                        base_general_names.add(name)
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        target_dir.mkdir(parents=True, exist_ok=True)

        for pattern in ("*.bat", "*.sh", "*.conf"):
            for script in source_root.glob(pattern):
                if script.name.lower().startswith("service"):
                    continue
                if script.name.lower() in base_general_names:
                    continue
                shutil.copy2(script, target_dir / script.name)

        for folder in ("bin", "lists", "lua", "utils"):
            (target_dir / folder).mkdir(parents=True, exist_ok=True)

        bin_suffixes = {".exe", ".dll", ".bin", ".sys", ".cmd", ".lua", ".so"}
        for item in (source_root / "bin").glob("*"):
            if not item.is_file():
                continue
            # ELF-бинарники (nfqws2) не имеют расширения.
            executable = bool(item.stat().st_mode & 0o111) and not item.suffix
            if item.suffix.lower() in bin_suffixes or executable:
                (target_dir / "bin").mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target_dir / "bin" / item.name)

        for item in (source_root / "lua").glob("*.lua"):
            (target_dir / "lua").mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target_dir / "lua" / item.name)

        base_lua = self.paths.runtime_dir / platform.RUNTIME_PACK / "lua"
        if base_lua.exists():
            for item in base_lua.glob("*.lua"):
                destination = target_dir / "lua" / item.name
                if not destination.exists():
                    shutil.copy2(item, destination)

        for item in (source_root / "lists").glob("*.txt"):
            (target_dir / "lists").mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target_dir / "lists" / item.name)

        base_utils = self.paths.runtime_dir / platform.RUNTIME_PACK / "utils"
        if base_utils.exists():
            for item in base_utils.glob("*"):
                if item.is_file():
                    (target_dir / "utils").mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, target_dir / "utils" / item.name)

        source_utils = source_root / "utils"
        if source_utils.exists():
            for item in source_utils.glob("*"):
                if item.is_file():
                    (target_dir / "utils").mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, target_dir / "utils" / item.name)

    def _ensure_icon_assets(self) -> None:
        icons_dir = self.paths.ui_assets_dir / "icons"
        try:
            icons_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        bundled_dir = Path(__file__).resolve().parent.parent / "assets" / "icons"
        for svg_file in sorted(bundled_dir.glob("*.svg")):
            target = icons_dir / svg_file.name
            # Refresh only the app icon when it changed; other icons may be a
            # richer canonical set in ui_assets and must not be downgraded.
            if target.exists() and svg_file.name != "app.svg":
                continue
            try:
                content = svg_file.read_text(encoding="utf-8")
            except OSError:
                continue
            if target.exists():
                try:
                    if target.read_text(encoding="utf-8") == content:
                        continue
                except (OSError, UnicodeError):
                    pass
            try:
                target.write_text(content, encoding="utf-8")
            except OSError:
                return

    def read_json(self, path: Path, default: Any | None = None) -> Any:
        if not path.exists():
            return default
        try:
            content = path.read_text(encoding="utf-8-sig")
        except OSError:
            return default
        if not content.strip():
            self._backup_invalid_json(path, "empty")
            return default
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            self._backup_invalid_json(path, "invalid")
            return default

    def write_json(self, path: Path, payload: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = asdict(payload) if is_dataclass(payload) else payload
        temp_path = path.with_name(f"{path.name}.tmp-{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}")
        try:
            with temp_path.open("w", encoding="utf-8") as file:
                json.dump(data, file, indent=2, ensure_ascii=False)
                file.write("\n")
            for attempt in range(3):
                try:
                    temp_path.replace(path)
                    break
                except (PermissionError, FileNotFoundError):
                    if attempt < 2:
                        time.sleep(0.1)
                    else:
                        with path.open("w", encoding="utf-8") as f:
                            json.dump(data, f, indent=2, ensure_ascii=False)
                            f.write("\n")
        finally:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass

    def _backup_invalid_json(self, path: Path, reason: str) -> None:
        if not path.exists():
            return
        stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S-%f")
        backup_path = path.with_name(f"{path.name}.{reason}-{stamp}.bak")
        try:
            shutil.copy2(path, backup_path)
        except OSError:
            pass

    def create_backup(self, source: Path, reason: str) -> Path:
        stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
        backup_dir = self.paths.backups_dir / f"{stamp}-{reason}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        destination = backup_dir / source.name
        if source.is_dir():
            shutil.copytree(source, destination, dirs_exist_ok=True)
        elif source.exists():
            shutil.copy2(source, destination)
        self._cleanup_old_backups()
        return backup_dir

    def _cleanup_old_backups(self, max_keep: int = 5) -> None:
        try:
            backups_dir = self.paths.backups_dir
            if not backups_dir.is_dir():
                return
            dirs = sorted(
                [d for d in backups_dir.iterdir() if d.is_dir()],
                key=lambda d: d.name,
                reverse=True,
            )
            for old in dirs[max_keep:]:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass

