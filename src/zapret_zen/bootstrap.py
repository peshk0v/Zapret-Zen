from dataclasses import asdict, dataclass
import logging
import os
from pathlib import Path
import shutil
import secrets
import sys
from typing import Any

from zapret_zen import branding
from zapret_zen.domain import AppPaths
from zapret_zen.runtime_env import build_channel, development_install_root, is_appimage, is_homebrew_path, is_packaged_runtime, packaged_install_root, packaged_resource_root
from zapret_zen.services import core_bridge
from zapret_zen.services import platform_compat as platform
from zapret_zen.ui.theme import load_theme_registry
from zapret_zen.services.autostart import AutostartManager
from zapret_zen.services.components import ProcessManager
from zapret_zen.services.diagnostics import DiagnosticsManager
from zapret_zen.services.files import FilesManager
from zapret_zen.services.logging_service import LoggingManager
from zapret_zen.services.merge import MergeEngine
from zapret_zen.services.mods import ModsManager
from zapret_zen.services.notifications import NotificationManager
from zapret_zen.services.profiles import ProfilesManager
from zapret_zen.services.discord_rpc import DiscordRPCService
from zapret_zen.services.settings import SettingsManager
from zapret_zen.services import translation as _tr
from zapret_zen.services.storage import StorageManager
from zapret_zen.services.update_backups import UpdateBackupManager
from zapret_zen.services.updates import UpdatesManager

logger = logging.getLogger(__name__)


def _is_system_install(install_root: Path) -> bool:
    """Системная установка (deb/rpm/AUR/AppImage/Homebrew) в отличие от распакованного tar.gz."""
    if platform.IS_MACOS:
        from zapret_zen.runtime_env import is_macos_app_bundle

        if is_homebrew_path(install_root) or is_homebrew_path(sys.executable):
            return True
        if is_macos_app_bundle(sys.executable) or is_macos_app_bundle(install_root):
            return True
        try:
            resolved = str(install_root.resolve())
        except OSError:
            resolved = str(install_root)
        return resolved.startswith("/Applications/") or resolved.startswith(
            "/System/Applications/"
        )
    if not platform.IS_LINUX:
        return False
    if is_appimage():
        # AppImage смонтирован только для чтения: состояние должно жить в
        # ~/.zapret-zen, как у deb/rpm/AUR, а не рядом с бинарником.
        return True
    # Homebrew/Linuxbrew kegs live under a user-writable prefix, but brew owns
    # and replaces them on upgrade; user state belongs in ~/.zapret-zen, not in
    # the versioned Cellar directory.
    if is_homebrew_path(install_root) or is_homebrew_path(sys.executable):
        return True
    try:
        resolved = str(install_root.resolve())
    except OSError:
        resolved = str(install_root)
    return any(
        resolved == prefix or resolved.startswith(prefix + "/")
        for prefix in ("/usr", "/opt", "/var", "/etc")
    )


def _migrate_legacy_portable_data(install_root: Path, data_root: Path) -> bool:
    """Переносит ``data/`` из старой portable-раскладки в APPDATA-профиль.

    Версии до 2.3 хранили ``data/`` рядом с exe; после перехода на APPDATA
    новый профиль пуст. Копируем только отсутствующие элементы и только если
    в целевом профиле ещё нет ``settings.json``, чтобы не перетереть
    действующие настройки.
    """
    if install_root == data_root:
        return False
    marker = data_root / ".legacy_portable_migrated"
    if marker.exists():
        return False
    legacy = install_root / "data"
    target = data_root / "data"
    try:
        if not legacy.is_dir():
            return False
        if (target / "settings.json").exists():
            # Профиль уже есть: помечаем, чтобы удаление настроек позже не
            # воскресило старые данные из каталога установки.
            marker.write_text("", encoding="utf-8")
            return False
        target.mkdir(parents=True, exist_ok=True)
        copied = False
        for entry in legacy.iterdir():
            destination = target / entry.name
            if destination.exists():
                continue
            try:
                if entry.is_dir():
                    shutil.copytree(entry, destination, dirs_exist_ok=True)
                else:
                    shutil.copy2(entry, destination)
                copied = True
            except OSError as error:
                logger.warning("legacy data migration: failed to copy %s: %s", entry, error)
        if copied:
            marker.write_text("", encoding="utf-8")
        return copied
    except OSError as error:
        logger.warning("legacy data migration failed: %s", error)
        return False


def _migrate_linux_legacy_xdg(data_root: Path) -> bool:
    """Копирует старый XDG-профиль Linux в ``~/.zapret-zen``.

    До перехода на единый профиль данные лежали в
    ``~/.local/share/Zapret-Zen``, конфиги — в ``~/.config/Zapret-Zen``,
    кэш — в ``~/.cache/zapret-zen``. Переносим отсутствующие элементы, не
    перетирая новый профиль; кэш не копируем — он пересоздаётся.
    """
    if not platform.IS_LINUX:
        return False
    marker = data_root / ".legacy_xdg_migrated"
    if marker.exists():
        return False
    sources = [
        source
        for source in (
            platform.legacy_linux_data_root(),
            platform.legacy_linux_config_root(),
        )
        if source.is_dir()
    ]
    if not sources:
        return False
    try:
        data_root.mkdir(parents=True, exist_ok=True)
        copied = False
        for source in sources:
            if source.resolve() == data_root.resolve():
                continue
            for entry in source.iterdir():
                if entry.name == "cache":
                    continue
                destination = data_root / entry.name
                if destination.exists():
                    continue
                try:
                    if entry.is_dir():
                        shutil.copytree(entry, destination, dirs_exist_ok=True)
                    else:
                        shutil.copy2(entry, destination)
                    copied = True
                except OSError as error:
                    logger.warning(
                        "legacy XDG migration: failed to copy %s: %s", entry, error
                    )
        marker.write_text("", encoding="utf-8")
        return copied
    except OSError as error:
        logger.warning("legacy XDG migration failed: %s", error)
        return False


@dataclass(slots=True)
class ApplicationContext:
    paths: AppPaths
    storage: StorageManager
    settings: SettingsManager
    logging: LoggingManager
    autostart: AutostartManager
    processes: ProcessManager
    mods: ModsManager
    notifications: NotificationManager
    merge: MergeEngine
    diagnostics: DiagnosticsManager
    updates: UpdatesManager
    update_backups: UpdateBackupManager
    profiles: ProfilesManager
    files: FilesManager
    discord_rpc: DiscordRPCService
    backend: Any | None = None


def bootstrap_application() -> ApplicationContext:
    core_bridge.require_native()
    if is_packaged_runtime():
        install_root = packaged_install_root()
        resource_root = packaged_resource_root()
        if platform.IS_MACOS:
            # Static assets (strategies/, sample_data/, strategies/zapret2-linux)
            # live in Contents/Resources inside a signed .app bundle. The
            # executable helper lives in Contents/MacOS; paths.install_root must
            # point at the read-only resource root so strategy lookup works.
            install_root = resource_root
    else:
        install_root = development_install_root(__file__)
        resource_root = install_root

    portable_flag = install_root / "portable.flag"
    channel = branding.normalize_channel(build_channel())
    isolated_beta_profile = channel in {
        branding.CHANNEL_BETA,
        branding.CHANNEL_UNKNOWN,
    }
    is_portable = (
        not is_packaged_runtime()
        or portable_flag.exists()
        or (platform.IS_LINUX and not _is_system_install(install_root))
    )
    if is_portable:
        data_root = install_root
        writable_root = install_root
        config_root = install_root
    elif platform.IS_WINDOWS:
        # Per-channel profile: stable keeps %APPDATA%\Zapret-Zen; beta/unknown
        # use %APPDATA%\Zapret-Zen Beta so installations coexist safely.
        data_root = platform.user_data_root()
        # Windows-раскладка исторически держит configs/runtime рядом с exe.
        writable_root = install_root
        config_root = install_root
        if not isolated_beta_profile:
            _migrate_legacy_portable_data(install_root, data_root)
    elif platform.IS_MACOS:
        # macOS: состояние в ~/Library/Application Support/<profile>,
        # кэш/логи — в ~/Library/Caches и ~/Library/Logs. .app-бандл только
        # для чтения; runtime/configs/mods живут в профиле пользователя.
        data_root = platform.user_data_root()
        writable_root = data_root
        config_root = platform.user_config_root()
        if not isolated_beta_profile:
            _migrate_legacy_portable_data(install_root, data_root)
    else:
        # Linux: состояние в профиле канала (~/.zapret-zen stable,
        # ~/.zapret-zen-beta beta), установочный каталог (/usr/lib) только для
        # чтения. runtime/configs/mods обязаны быть записываемыми.
        data_root = platform.user_data_root()
        writable_root = data_root
        config_root = platform.user_config_root()
        if not isolated_beta_profile:
            _migrate_linux_legacy_xdg(data_root)
            _migrate_legacy_portable_data(install_root, data_root)

    runtime_dir = writable_root / "runtime"
    ui_assets_dir = install_root / "ui_assets"
    if platform.IS_MACOS:
        # In a Nuitka .app bundle resources live in Contents/Resources.
        bundled_ui_assets = resource_root / "ui_assets"
        if bundled_ui_assets.is_dir():
            ui_assets_dir = bundled_ui_assets
    sample_data_dir = writable_root / "sample_data"
    themes_dir = config_root / "themes"
    _hydrate_bundled_assets(
        resource_root=resource_root,
        install_root=install_root,
        runtime_dir=runtime_dir,
        ui_assets_dir=ui_assets_dir,
        sample_data_dir=sample_data_dir,
        themes_dir=themes_dir,
        configs_dir=config_root / "configs",
        default_packs_dir=writable_root / "default_packs",
    )

    if platform.IS_MACOS:
        cache_dir = platform.user_cache_root()
        logs_dir = platform.user_logs_root()
    else:
        cache_dir = data_root / "cache"
        logs_dir = data_root / "logs"
    paths = AppPaths(
        install_root=install_root,
        core_dir=install_root / "core",
        runtime_dir=runtime_dir,
        configs_dir=config_root / "configs",
        default_packs_dir=writable_root / "default_packs",
        mods_dir=writable_root / "mods",
        merged_runtime_dir=writable_root / "merged_runtime",
        backups_dir=data_root / "backups",
        cache_dir=cache_dir,
        logs_dir=logs_dir,
        data_dir=data_root / "data",
        ui_assets_dir=ui_assets_dir,
        themes_dir=themes_dir,
        is_portable=is_portable,
    )
    storage = StorageManager(paths)
    storage.ensure_layout()

    load_theme_registry(paths.themes_dir)

    settings = SettingsManager(storage)
    logging = LoggingManager(storage)
    autostart = AutostartManager(logging)
    processes = ProcessManager(storage, logging, settings)
    notifications = NotificationManager(storage)
    merge = MergeEngine(storage, logging, settings)
    mods = ModsManager(storage, logging, merge, settings, processes=processes)
    diagnostics = DiagnosticsManager(storage, logging, processes, mods, merge)
    updates = UpdatesManager(storage, logging, processes=processes)
    update_backups = UpdateBackupManager(storage, logging)
    profiles = ProfilesManager(storage)
    files = FilesManager(storage, settings)
    discord_rpc = DiscordRPCService()
    _prime_first_run_state(settings, processes)

    try:
        from zapret_zen import __version__ as app_version

        logging.log(
            "info",
            "Application started",
            app=branding.application_name(),
            version=app_version,
            build_channel=branding.current_channel(),
            update_channel=branding.update_channel(),
            install_root=str(install_root),
            data_root=str(data_root),
        )
    except Exception as error:  # noqa: BLE001 - startup logging must not break bootstrap
        logger.warning("application start logging failed: %s", error)

    _tr.set_language(settings.get().language)
    try:
        from zapret_zen.services import macos_integration

        macos_integration.log_platform_context(logging, paths)
    except Exception as error:  # noqa: BLE001 - startup logging must not break bootstrap
        logger.warning("platform context logging failed: %s", error)

    return ApplicationContext(
        paths=paths,
        storage=storage,
        settings=settings,
        logging=logging,
        autostart=autostart,
        processes=processes,
        mods=mods,
        notifications=notifications,
        merge=merge,
        diagnostics=diagnostics,
        updates=updates,
        update_backups=update_backups,
        profiles=profiles,
        files=files,
        discord_rpc=discord_rpc,
        backend=None,
    )


def build_startup_snapshot(context: ApplicationContext) -> dict[str, Any]:
    current = context.settings.get()
    general_options = list(context.processes.list_zapret_generals())
    if not str(current.selected_zapret_general or "").strip() and general_options:
        context.settings.update(selected_zapret_general=str(general_options[0]["id"]))
        current = context.settings.get()
    return {
        "components": [asdict(item) for item in context.processes.list_components()],
        "states": [asdict(item) for item in context.processes.list_states()],
        "settings": {
            "selected_zapret_general": current.selected_zapret_general,
            "favorite_zapret_generals": list(current.favorite_zapret_generals or []),
            "enabled_mod_ids": list(current.enabled_mod_ids or []),
            "selected_runtime_mode": getattr(current, "selected_runtime_mode", "zapret"),
        },
        "general_options": general_options,
    }


def _prime_first_run_state(settings: SettingsManager, processes: ProcessManager) -> None:
    current = settings.get()
    changes: dict[str, Any] = {}
    if not (current.tg_proxy_secret or "").strip():
        changes["tg_proxy_secret"] = secrets.token_hex(16)
    if str(current.zapret_ipset_mode or "").strip() not in {"loaded", "none", "any"}:
        changes["zapret_ipset_mode"] = "loaded"
    if str(current.zapret_game_filter_mode or "").strip() not in {"disabled", "tcp", "udp", "tcpudp"}:
        changes["zapret_game_filter_mode"] = "disabled"
    if changes:
        settings.update(**changes)


def _hydrate_bundled_assets(
    resource_root: Path,
    install_root: Path,
    runtime_dir: Path,
    ui_assets_dir: Path,
    sample_data_dir: Path,
    themes_dir: Path,
    configs_dir: Path | None = None,
    default_packs_dir: Path | None = None,
) -> None:
    bundled_runtime = resource_root / "runtime"
    bundled_ui_assets = resource_root / "ui_assets"
    bundled_sample_data = resource_root / "sample_data"
    bundled_themes = resource_root / "themes"
    bundled_configs = resource_root / "configs"
    bundled_default_packs = resource_root / "default_packs"

    def _merge_missing(source: Path, target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        for entry in source.iterdir():
            destination = target / entry.name
            if entry.is_dir():
                _merge_missing(entry, destination)
            elif not destination.exists():
                shutil.copy2(entry, destination)

    pairs = [
        (bundled_runtime, runtime_dir),
        (bundled_ui_assets, ui_assets_dir),
        (bundled_sample_data, sample_data_dir),
        (bundled_themes, themes_dir),
    ]
    if configs_dir is not None:
        pairs.append((bundled_configs, configs_dir))
    if default_packs_dir is not None:
        pairs.append((bundled_default_packs, default_packs_dir))
    for source, target in pairs:
        if not source.exists():
            continue
        try:
            if source.resolve() == target.resolve():
                continue
            # Докладываем отсутствующие файлы, не перетирая пользовательские.
            _merge_missing(source, target)
        except OSError as error:
            # Установочный каталог пакета может быть только для чтения:
            # ассеты уже лежат рядом с бинарником, копия не обязательна.
            logger.warning("asset hydration skipped for %s: %s", target, error)
