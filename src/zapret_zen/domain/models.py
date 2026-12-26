from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class ThemeDefinition:
    id: str
    name: dict[str, str]
    is_light: bool
    stylesheet: str


def _default_routing_settings() -> dict[str, Any]:
    return {
        "auto_apply": True,
        "periodic_optimization_enabled": True,
        "schedule": {
            "run_on_startup": True,
            "periodic_enabled": True,
            "interval_minutes": 60,
        },
        "policy": {
            "coverage_margin": 0.05,
            "latency_margin_ms": 50.0,
            "required_stable_observations": 2,
            "failure_threshold": 3,
            "min_switch_interval_secs": 1800,
            "settle_window_secs": 300,
        },
        "history": {
            "max_age_days": 30,
            "max_entries": 1000,
        },
    }


DEFAULT_ACCENT_COLOR = "#bfc3c9"


@dataclass
class AppSettings:
    theme: str = "system"
    accent_color: str = DEFAULT_ACCENT_COLOR
    language: str = "en"
    start_in_tray: bool = False
    autostart_windows: bool = False
    auto_run_components: bool = False
    check_updates_on_start: bool = False
    auto_update_enabled: bool = True
    update_backup_keep_count: int = 2
    update_branch: str = "release"
    notifications_enabled: bool = True
    tray_notifications_enabled: bool = True
    work_root: str = ""
    active_profile_id: str = "default"
    enabled_component_ids: list[str] = field(default_factory=list)
    autostart_component_ids: list[str] = field(default_factory=list)
    component_selection_initialized: bool = False
    enabled_mod_ids: list[str] = field(default_factory=list)
    pending_mod_welcome: dict[str, str] = field(default_factory=dict)
    seen_mod_welcomes: dict[str, str] = field(default_factory=dict)
    mods_index_url: str = ""
    app_update_url: str = ""
    tg_proxy_host: str = "127.0.0.1"
    tg_proxy_port: int = 1443
    tg_proxy_secret: str = ""
    tg_proxy_dc_ip: str = "2:149.154.167.220\n4:149.154.167.220"
    tg_proxy_cfproxy_enabled: bool = True
    tg_proxy_cfproxy_priority: bool = True
    tg_proxy_cfproxy_domain: str = ""
    tg_proxy_fake_tls_domain: str = ""
    tg_proxy_buf_kb: int = 256
    tg_proxy_pool_size: int = 4
    tg_proxy_link_prompt_signature: str = ""
    tg_proxy_link_dialog_shown: bool = False
    tg_proxy_media_mode: str = "default"
    tg_proxy_tuning_done: bool = False
    selected_zapret_general: str = ""
    favorite_zapret_generals: list[str] = field(default_factory=list)
    general_autotest_done: bool = False
    selected_service_ids: list[str] = field(default_factory=list)
    favorite_service_ids: list[str] = field(default_factory=list)
    selected_runtime_mode: str = "zapret"
    zapret_ipset_mode: str = "loaded"
    zapret_game_filter_mode: str = "disabled"
    # Youtube WS (zapret-discord-youtube 2.x): disabled | ws-fake | ws-disorder | ws-disorder2.
    # По умолчанию включён (ws-disorder) — так же, как upstream при отсутствии
    # utils/youtube_ws.enabled.
    youtube_ws_mode: str = "ws-disorder"
    zapret_udp_exclude_ports: str = "51820"
    zapret_block_quic: bool = False
    selected_dns_preset: str = ""
    dns_custom_server: bool = False
    dns_custom_doh: str = ""
    apply_update_on_next_launch: bool = False
    dismissed_app_update_key: str = ""
    dismissed_component_updates: dict[str, str] = field(default_factory=dict)
    discord_rpc_enabled: bool = True
    window_geometry: str = ""
    advanced_window_geometry: str = ""
    # Domain → strategy routes (see ``zapret_zen.domain.routing``). Kept as plain
    # mappings so the Rust settings loader and this dataclass write one file;
    # ``normalize_rules`` turns them into ``RoutingRule`` objects at the point
    # of use. An empty list (the default) means "no routing", so old settings
    # files need no migration.
    routing_rules: list[dict[str, Any]] = field(default_factory=list)
    # Монотонная ревизия конфигурации маршрутизации: увеличивается при
    # изменении routing_rules, чтобы обнаруживать устаревшие записи.
    routing_revision: int = 0
    # Каноническая типизированная конфигурация маршрутизации (API v1).
    routing_config: Any = None
    # Централизованные настройки поведения маршрутизации.
    routing_settings: dict[str, Any] = field(default_factory=_default_routing_settings)


@dataclass(slots=True)
class ComponentDefinition:
    id: str
    name: str
    description: str
    version: str
    source: str
    command: list[str]
    enabled: bool = True
    autostart: bool = True


@dataclass(slots=True)
class ComponentState:
    component_id: str
    status: str = "stopped"
    pid: int | None = None
    last_error: str = ""


@dataclass(slots=True)
class ConfigProfile:
    id: str
    name: str
    description: str
    base_config_path: str
    settings_snapshot: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ModIndexItem:
    id: str
    name: str
    description: str
    author: str
    version: str
    source_url: str
    category: str = "general"
    tags: list[str] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    changelog: str = ""


@dataclass(slots=True)
class InstalledMod:
    id: str
    version: str
    path: str
    name: str = ""
    author: str = ""
    description: str = ""
    source_url: str = ""
    enabled: bool = False
    source_type: str = "generic"
    general_scripts: list[str] = field(default_factory=list)
    emoji: str = ""
    installed_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())


@dataclass(slots=True)
class MergeState:
    profile_id: str
    merged_path: str
    active_layers: list[str]
    rebuilt_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())


@dataclass(slots=True)
class BackupSnapshot:
    id: str
    created_at: str
    reason: str
    path: str


@dataclass(slots=True)
class UpdateBackupInfo:
    """Именованный бэкап установочной директории перед обновлением приложения.

    Живёт в ``backups_dir/update/<id>/``: ``payload/`` — только заменяемые при
    апдейте файлы (минус preserve-каталоги), ``backup.json`` — метаданные с
    кэшированным размером, чтобы не гонять обход дерева при каждом открытии UI.
    """

    id: str
    version_from: str
    created_at: str
    size_bytes: int
    path: str


def format_bytes(num: float) -> str:
    """Человекочитаемый размер (русская типографика: байт/КБ/МБ/ГБ)."""
    value = float(num)
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if abs(value) < 1024.0 or unit == "ТБ":
            if unit == "Б":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}".replace(".0 ", " ")
        value /= 1024.0
    return f"{value:.1f} ТБ"


@dataclass(slots=True)
class UpdateInfo:
    target: str
    current_version: str
    latest_version: str
    status: str
    changelog: str = ""


@dataclass(slots=True)
class ReleaseEntry:
    version: str
    body: str
    html_url: str
    is_latest: bool = False


@dataclass(slots=True)
class DiagnosticResult:
    name: str
    status: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class LogEntry:
    timestamp: str
    level: str
    message: str
    context: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class NotificationEntry:
    id: str
    level: str
    title: str
    message: str
    source: str = "app"
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    read: bool = False
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AppPaths:
    install_root: Path
    core_dir: Path
    runtime_dir: Path
    configs_dir: Path
    default_packs_dir: Path
    mods_dir: Path
    merged_runtime_dir: Path
    backups_dir: Path
    cache_dir: Path
    logs_dir: Path
    data_dir: Path
    ui_assets_dir: Path
    themes_dir: Path
    is_portable: bool = False


@dataclass(slots=True)
class FileRecord:
    path: str
    relative_path: str
    size: int
