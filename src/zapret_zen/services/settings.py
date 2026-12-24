from __future__ import annotations

import json
import locale
import logging
import sys
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from zapret_zen.domain import AppSettings
from zapret_zen.services import core_bridge
from zapret_zen.services.service_catalog import SERVICE_PRESET_IDS
from zapret_zen.services.storage import StorageManager
from zapret_zen.services.zapret_v2_state import (
    APP_GAME_FILTER_MODES,
    DEFAULT_YOUTUBE_WS_MODE,
    YOUTUBE_WS_MODES,
    settings_game_filter_mode,
)

if sys.platform.startswith("win"):
    import winreg

logger = logging.getLogger(__name__)

# Telegram proxy DC targets. The legacy defaults (.51/.91) are blocked on many
# networks; tg-ws-proxy-rs itself defaults to the reachable proxy endpoint .220.
LEGACY_TG_DC_IP = "2:149.154.167.51\n4:149.154.167.91"
DEFAULT_TG_DC_IP = "2:149.154.167.220\n4:149.154.167.220"


class SettingsManager:
    WINDOWS_STRATEGY_PREFIX = "windows-strategies|"
    WINDOWS_STRATEGY_MIGRATION = "linux_windows_strategy_demoted.flag"

    def __init__(self, storage: StorageManager) -> None:
        self.storage = storage
        self._settings_path = self.storage.paths.data_dir / "settings.json"
        self._settings = self.load()
        self._last_saved = asdict(self._settings)
        self._on_save_callbacks: list[Callable[[], None]] = []
        self._migrate_linux_windows_strategy()

    def _migrate_linux_windows_strategy(self) -> None:
        """Drop a Windows-pack strategy from a Linux profile.

        Translated Windows ALT* profiles run under nfqws2 but do not defeat the
        DPI, and auto-tuning could still land on one after the native pack
        failed a probe. The Windows bundle is no longer listed on Linux, so any
        selection that points at it is stale: clear it and let the next launch
        pick a native strategy.
        """
        from zapret_zen.services import platform_compat as platform

        if not platform.IS_LINUX:
            return
        selected = str(getattr(self._settings, "selected_zapret_general", "") or "")
        if not selected.startswith(self.WINDOWS_STRATEGY_PREFIX):
            return
        logger.info("settings: dropping translated Windows strategy %s on Linux", selected)
        self.update(selected_zapret_general="", general_autotest_done=False)

    def add_on_save_callback(self, callback: Callable[[], None]) -> None:
        self._on_save_callbacks.append(callback)

    def remove_on_save_callback(self, callback: Callable[[], None]) -> None:
        try:
            self._on_save_callbacks.remove(callback)
        except ValueError:
            pass

    def load(self) -> AppSettings:
        if core_bridge.enabled():
            settings = self._load_with_rust()
            if settings is not None:
                return settings
        return self._load_with_python()

    def _load_with_rust(self) -> AppSettings | None:
        """Загрузка через ``zapret_zen_core.settings_load_json``.

        Rust выполняет миграции и, если нужно, переписывает файл
        (``SettingsManager.load()``). Определение языка и темы ОС остаётся здесь:
        ядро не знает про Windows и локаль, поэтому для отсутствующих ключей
        оно оставляет значения по умолчанию.
        """
        raw = self._read_raw()
        payload = core_bridge.settings_load_json(str(self._settings_path))
        if not isinstance(payload, str):
            logger.warning(
                "settings: Rust load unavailable for %s, using the Python loader",
                self._settings_path,
            )
            return None
        try:
            values = json.loads(payload)
        except ValueError as exc:
            logger.warning("settings: Rust load returned invalid JSON (%s), using Python", exc)
            return None
        if not isinstance(values, dict):
            logger.warning("settings: Rust load returned %s, using Python", type(values).__name__)
            return None

        allowed = {field.name for field in AppSettings.__dataclass_fields__.values()}
        filtered = {key: value for key, value in values.items() if key in allowed}
        try:
            settings = AppSettings(**filtered)
        except TypeError as exc:
            logger.warning("settings: Rust payload does not fit AppSettings (%s), using Python", exc)
            return None

        changed = False
        if not raw.get("language"):
            settings.language = self._detect_system_language()
            changed = True
        if not raw.get("theme"):
            settings.theme = self._detect_system_theme()
            changed = True
        if changed:
            self._write_settings(settings)
        return settings

    def _read_raw(self) -> dict[str, Any]:
        """Сырой объект настроек без побочных эффектов.

        Нужен только чтобы понять, есть ли в файле ``language``/``theme``:
        миграции и резервные копии делает Rust, повторный
        ``StorageManager.read_json`` создал бы второй ``.bak``.
        """
        try:
            text = self._settings_path.read_text(encoding="utf-8-sig")
        except OSError:
            return {}
        if not text.strip():
            return {}
        try:
            value = json.loads(text)
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def _load_with_python(self) -> AppSettings:
        raw = self.storage.read_json(self._settings_path, default={}) or {}
        allowed = {field.name for field in AppSettings.__dataclass_fields__.values()}
        raw = {key: value for key, value in raw.items() if key in allowed}
        settings = AppSettings(**raw)
        changed = False

        # One-time migration: preserve defaults from components.json on first load only.
        if not bool(raw.get("component_selection_initialized", False)):
            components_raw = self.storage.read_json(self.storage.paths.data_dir / "components.json", default=[]) or []
            if isinstance(components_raw, list):
                enabled_defaults: list[str] = []
                autostart_defaults: list[str] = []
                for item in components_raw:
                    if not isinstance(item, dict):
                        continue
                    cid = str(item.get("id", "")).strip()
                    if not cid:
                        continue
                    if bool(item.get("enabled", False)):
                        enabled_defaults.append(cid)
                    if bool(item.get("autostart", False)):
                        autostart_defaults.append(cid)
                settings.enabled_component_ids = enabled_defaults
                settings.autostart_component_ids = autostart_defaults
            settings.component_selection_initialized = True
            changed = True

        if not raw.get("language"):
            settings.language = self._detect_system_language()
            changed = True

        old_theme = raw.get("theme", "")
        old_accent = raw.get("accent_color", "")
        if old_theme and old_theme not in {"light", "dark", "oled"}:
            # Migration from old theme system to new mode + accent
            old_theme_lower = old_theme.lower().replace(" ", "_")
            if old_theme == "midnight":
                settings.theme = "dark"
                if not old_accent:
                    settings.accent_color = "#7380ff"
                changed = True
            elif old_theme_lower in ("light_blue", "light blue"):
                settings.theme = "light"
                if not old_accent:
                    settings.accent_color = "#3b82f6"
                changed = True
            elif old_theme_lower in ("night", "dark"):
                settings.theme = "dark"
                if not old_accent:
                    settings.accent_color = "#7380ff"
                changed = True
            elif old_theme_lower == "oled":
                settings.theme = "oled"
                if not old_accent:
                    settings.accent_color = "#7380ff"
                changed = True
            else:
                # Other external themes -> light with default accent
                settings.theme = "light"
                if not old_accent:
                    settings.accent_color = "#7380ff"
                changed = True
        elif not old_theme:
            settings.theme = self._detect_system_theme()
            changed = True
        if old_accent and len(old_accent) == 7 and old_accent[0] == "#":
            settings.accent_color = old_accent

        if raw.get("zapret_ipset_mode") not in {"loaded", "none", "any"}:
            settings.zapret_ipset_mode = "loaded"
            changed = True

        if raw.get("zapret_game_filter_mode") in {"all", "tcpudp"}:
            settings.zapret_game_filter_mode = settings_game_filter_mode(raw.get("zapret_game_filter_mode"))
            changed = True
        elif raw.get("zapret_game_filter_mode") == "auto":
            settings.zapret_game_filter_mode = "disabled"
            changed = True
        elif raw.get("zapret_game_filter_mode") not in APP_GAME_FILTER_MODES:
            settings.zapret_game_filter_mode = "disabled"
            changed = True

        if raw.get("selected_runtime_mode") not in {"zapret"}:
            settings.selected_runtime_mode = "zapret"
            changed = True

        raw_ws_mode = raw.get("youtube_ws_mode")
        normalized_ws_mode = str(raw_ws_mode or "").strip().lower()
        if normalized_ws_mode not in YOUTUBE_WS_MODES:
            # Ключа нет, значение пустое или неизвестно (старые settings.json,
            # режим из будущей версии upstream) — режим upstream по умолчанию.
            settings.youtube_ws_mode = DEFAULT_YOUTUBE_WS_MODE
            changed = True
        else:
            settings.youtube_ws_mode = normalized_ws_mode

        # check_updates_on_start (проверка обновлений при старте) и
        # auto_update_enabled (авто-загрузка/применение новой версии) — независимые
        # флаги. auto_update_enabled — источник истины для silent-download и ручного
        # apply; check_updates_on_start гейтит только стартовую проверку. Они не
        # коллапсируются друг в друга; отсутствующий ключ получает дефолт модели
        # (check_updates_on_start=False).

        # Зажим количества сохраняемых бэкапов в допустимый диапазон слайдера.
        try:
            keep = int(settings.update_backup_keep_count)
        except (TypeError, ValueError):
            keep = 2
        keep = max(1, min(5, keep))
        if keep != settings.update_backup_keep_count:
            settings.update_backup_keep_count = keep
            changed = True

        dc_ip_raw = str(settings.tg_proxy_dc_ip or "").strip()
        if not dc_ip_raw or dc_ip_raw == LEGACY_TG_DC_IP:
            settings.tg_proxy_dc_ip = DEFAULT_TG_DC_IP
            changed = True
        else:
            dc_ips_present = set()
            for part in dc_ip_raw.replace("\n", ",").split(","):
                token = part.strip()
                if token and ":" in token:
                    dc_ips_present.add(token.split(":")[0])
            if "2" not in dc_ips_present and "4" in dc_ips_present:
                settings.tg_proxy_dc_ip = DEFAULT_TG_DC_IP
                changed = True

        selected_service_ids = raw.get("selected_service_ids", [])
        if not isinstance(selected_service_ids, list):
            settings.selected_service_ids = []
            changed = True
        else:
            migrated_service_ids: list[str] = []
            for item in selected_service_ids:
                if not isinstance(item, str):
                    continue
                text = item.strip()
                if not text:
                    continue
                mapped = "clouds" if text == "steam" else "fortnite" if text == "twitch" else text
                if mapped not in migrated_service_ids:
                    migrated_service_ids.append(mapped)
            normalized_service_ids = migrated_service_ids
            if normalized_service_ids != list(settings.selected_service_ids):
                settings.selected_service_ids = normalized_service_ids
                changed = True
            if "fortnite" in normalized_service_ids:
                if settings.zapret_ipset_mode != "any":
                    settings.zapret_ipset_mode = "any"
                    changed = True
                if settings.zapret_game_filter_mode != "tcpudp":
                    settings.zapret_game_filter_mode = "tcpudp"
                    changed = True

        if changed:
            self.storage.write_json(self._settings_path, asdict(settings))
        return settings

    def get(self) -> AppSettings:
        return self._settings

    def reload(self) -> AppSettings:
        self._settings = self.load()
        return self._settings

    def update(self, **changes: object) -> AppSettings:
        # Reload first so fields changed by the Rust sidecar are not replaced
        # by a stale in-memory copy.
        try:
            current = self.reload()
        except Exception:
            current = self._settings
        routing_changed = (
            "routing_rules" in changes
            and changes.get("routing_rules") != current.routing_rules
        )
        for key, value in changes.items():
            setattr(self._settings, key, value)
        if routing_changed and "routing_revision" not in changes:
            self._settings.routing_revision = int(self._settings.routing_revision or 0) + 1
        self.save()
        return self._settings

    def save(self) -> None:
        # Merge only the fields changed in memory into the current on-disk
        # file, so a direct `settings.get().field = ...; settings.save()` (or
        # a change made by the Rust sidecar) is not overwritten by a stale copy.
        desired = asdict(self._settings)
        previous = getattr(self, "_last_saved", None)
        if isinstance(previous, dict):
            try:
                fresh = self.load()
            except Exception:
                fresh = self._settings
            for key, value in desired.items():
                if key in previous and value != previous[key]:
                    setattr(fresh, key, value)
            self._settings = fresh
        self._write_settings(self._settings)
        self._last_saved = asdict(self._settings)
        for cb in self._on_save_callbacks:
            try:
                cb()
            except Exception:
                pass

    def _write_settings(self, settings: AppSettings) -> None:
        """Записать настройки; Rust-путь, при отказе — ``StorageManager``."""
        payload = asdict(settings)
        if core_bridge.enabled():
            warnings = core_bridge.settings_save_json(
                str(self._settings_path),
                json.dumps(payload, ensure_ascii=False),
            )
            if isinstance(warnings, str):
                if warnings.strip():
                    logger.warning("settings: Rust save warnings: %s", warnings)
                return
            logger.warning(
                "settings: Rust save failed for %s, writing with the Python storage",
                self._settings_path,
            )
        self.storage.write_json(self._settings_path, payload)

    def _detect_system_language(self) -> str:
        if sys.platform.startswith("win"):
            try:
                import ctypes
                lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
                primary = lang_id & 0x3FF
                return "ru" if primary == 0x19 else "en"
            except Exception:
                pass
        try:
            locale_name = (locale.getdefaultlocale()[0] or "").lower()
        except Exception:
            locale_name = ""
        return "ru" if locale_name.startswith("ru") else "en"

    def _detect_system_theme(self) -> str:
        if not sys.platform.startswith("win"):
            return "dark"
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                0,
                winreg.KEY_READ,
            ) as key:
                value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return "light" if int(value) == 1 else "dark"
        except Exception:
            return "dark"
