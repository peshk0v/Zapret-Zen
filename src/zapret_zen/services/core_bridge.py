"""Мост к нативному ядру ``zapret_zen_core``.

Модуль импортируется лениво и никогда не пробрасывает ``ImportError`` наружу:
пока Rust-ядро не собрано, :func:`available` возвращает ``False``, а обёртки
возвращают ``None`` либо результат переданного ``fallback``. Благодаря этому
импорт безопасен и в собранном, и в «чистом» окружении.

Rust-ядро обязательно: ``ZAPRET_ZEN_CORE`` больше не переключает реализацию.
Если модуль не собран, :func:`require_native` выбрасывает понятную ошибку с
командой сборки, а не включает молчаливый Python-fallback.

Этап 10 добавляет фасад для доменных функций этапов 8–9 (tg-ws-proxy,
диагностика, автотюн, моды, обновления). Каждая обёртка сохраняет контракт
``_invoke`` + ``fallback`` и возвращает ``None`` (или ``False``), когда Rust-путь
выключен или модуль устарел.
"""

from __future__ import annotations

import copy
import dataclasses
import importlib
import json
from collections.abc import Callable, Mapping
from typing import Any

ENV_FLAG = "ZAPRET_ZEN_CORE"
RUST_VALUE = "rust"

_module: Any = None
_resolved = False


def _native_module() -> Any:
    """Импортировать модуль один раз; ``None``, если он не собран."""
    global _module, _resolved
    if not _resolved:
        try:
            _module = importlib.import_module("zapret_zen_core")
        except Exception:  # noqa: BLE001 - битый .pyd тоже не должен ломать UI
            _module = None
        _resolved = True
    return _module


def available() -> bool:
    """Собран ли нативный модуль и импортируется ли он."""
    return _native_module() is not None


def version() -> str | None:
    """Версия нативного ядра или ``None``, если модуль недоступен."""
    module = _native_module()
    if module is None:
        return None
    value = getattr(module, "__version__", None)
    return str(value) if value else None


def enabled() -> bool:
    """Собран ли нативный модуль. Флаг ``ZAPRET_ZEN_CORE`` больше не действует."""
    return available()


def require_native() -> None:
    """Tребовать нативное ядро с инструкцией по сборке (этап 7)."""
    if available():
        return
    raise RuntimeError(
        "Нативное ядро zapret_zen_core не найдено. Соберите его командой "
        "`VIRTUAL_ENV=$PWD/.venv maturin develop --release "
        "--manifest-path core-rs/crates/zen-py/Cargo.toml`; "
        "Python-fallback удалён."
    )


def _invoke(
    name: str,
    args: tuple[Any, ...],
    fallback: Callable[[], Any] | None,
) -> Any:
    """Вызвать функцию нативного модуля; при любой проблеме — fallback."""
    if enabled():
        module = _native_module()
        function = getattr(module, name, None)
        if function is None:
            raise RuntimeError(
                f"Нативное ядро не экспортирует `{name}`. Пересоберите модуль: "
                "`VIRTUAL_ENV=$PWD/.venv maturin develop --release "
                "--manifest-path core-rs/crates/zen-py/Cargo.toml`."
            )
        return function(*args)
    if fallback is not None:
        return fallback()
    return None


def parse_strategy(
    text: str,
    variables: Mapping[str, str],
    *,
    fallback: Callable[[], Any] | None = None,
) -> list[str] | None:
    """Аргументы ``winws2.exe`` из ``.bat`` (``StrategyCommand.argv``)."""
    return _invoke("parse_strategy", (text, dict(variables)), fallback)


def merge_lists(
    filename: str,
    existing: list[str],
    incoming: list[str],
    opposite: list[str] | None = None,
    *,
    fallback: Callable[[], Any] | None = None,
) -> list[str] | None:
    """Слияние списка с учётом конфликтной таблицы ``list-*``/``ipset-*``."""
    return _invoke(
        "merge_lists",
        (filename, list(existing), list(incoming), list(opposite or ())),
        fallback,
    )


def normalize_domain(
    value: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Нормализация пользовательского домена (``FilesManager._normalize_domain``)."""
    return _invoke("normalize_domain", (value,), fallback)


def normalize_ip(
    value: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Нормализация IP/подсети (``FilesManager._normalize_ip``)."""
    return _invoke("normalize_ip", (value,), fallback)


def smart_normalize_domain(
    value: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Домен для smart-маршрутизации (``smart_autoselect.normalize_domain``)."""
    return _invoke("smart_normalize_domain", (str(value),), fallback)


def smart_select_json(
    scans_json: str,
    domains_json: str,
    cancelled: bool = False,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Решение умного автоподбора по матрице сканов как JSON.

    ``None`` означает, что Rust-путь выключен, модуль не собран или вызов
    упал: вызывающая сторона обязана использовать Python-реализацию.
    """
    return _invoke(
        "smart_select_json",
        (str(scans_json), str(domains_json), bool(cancelled)),
        fallback,
    )


def parse_ping_latency(
    output: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> float | None:
    """Задержка из вывода ``ping`` в миллисекундах (``components``)."""
    return _invoke("parse_ping_latency", (str(output),), fallback)


def probe_target(
    target: Mapping[str, Any],
    *,
    fallback: Callable[[], Any] | None = None,
) -> dict[str, Any] | None:
    """Выполнить одну диагностическую пробу (``curl``/``ping``) в Rust."""
    payload = _invoke(
        "probe_target_json",
        (json.dumps(dict(target), ensure_ascii=False),),
        None,
    )
    if isinstance(payload, str):
        try:
            value = json.loads(payload)
        except ValueError:
            value = None
        if isinstance(value, dict):
            return value
    if fallback is not None:
        return fallback()
    return None


def probe_youtube_ws(
    url: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """YouTube WS-сигнал через range GET (``zapret_probes``)."""
    return _invoke("probe_youtube_ws", (str(url),), fallback)


def compose_routing(
    base_argv: list[str],
    rules: Any,
    strategies: Mapping[str, Any],
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Собрать argv с маршрутами (``strategy_composer.compose_with_report``)."""
    return _invoke(
        "compose_routing_json",
        (
            json.dumps([str(item) for item in base_argv], ensure_ascii=False),
            json.dumps(rules, ensure_ascii=False),
            json.dumps(
                {str(key): [str(item) for item in value] for key, value in dict(strategies).items()},
                ensure_ascii=False,
            ),
        ),
        fallback,
    )


def subtract_port_ranges(
    value: str,
    excluded: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Диапазоны портов минус исключённые, в компактной записи ``a,b-c``."""
    return _invoke("subtract_port_ranges", (value, excluded), fallback)


def exclude_udp_ports(
    args: list[str],
    excluded: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> list[str] | None:
    """Переписать ``--wf-udp*``/``--filter-udp`` с учётом исключённых портов."""
    return _invoke("exclude_udp_ports", (list(args), excluded), fallback)


def apply_hosts_block(
    content: str,
    entries: list[str],
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Заменить управляемый блок в ``hosts``, сохранив остальное содержимое."""
    return _invoke("apply_hosts_block", (content, list(entries)), fallback)


def action_source(
    action: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Подсистема ошибки действия (``backend_worker._action_error_source``)."""
    return _invoke("action_source", (action,), fallback)


def settings_load_json(
    path: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Настройки после миграций ``SettingsManager.load()`` как JSON-строка.

    Возвращает ``None``, если Rust-путь выключен, модуль не собран или вызов
    упал: вызывающая сторона обязана откатиться на Python.
    """
    return _invoke("settings_load_json", (str(path),), fallback)


def settings_save_json(
    path: str,
    payload: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Записать полный объект настроек; возвращает предупреждения текстом.

    ``None`` означает, что Rust-путь недоступен или запись не удалась и нужен
    Python-fallback.
    """
    return _invoke("settings_save_json", (str(path), payload), fallback)


def _python_default_settings() -> dict[str, Any]:
    """Значения по умолчанию из dataclass ``AppSettings`` (Python-путь)."""
    from zapret_zen.domain.models import AppSettings

    values: dict[str, Any] = {}
    for item in dataclasses.fields(AppSettings):
        if item.default is not dataclasses.MISSING:
            values[item.name] = copy.deepcopy(item.default)
        elif item.default_factory is not dataclasses.MISSING:
            values[item.name] = copy.deepcopy(item.default_factory())
    return values
def default_settings(
    *,
    fallback: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Настройки по умолчанию как dict; Python-путь используется при отказе."""
    payload = _invoke("default_settings_json", (), None)
    if isinstance(payload, str):
        try:
            value = json.loads(payload)
        except ValueError:
            value = None
        if isinstance(value, dict):
            return value
    if fallback is not None:
        result = fallback()
        return result if isinstance(result, dict) else _python_default_settings()
    return _python_default_settings()


def serialize_paths(paths: Any, settings: Mapping[str, Any] | None = None) -> str:
    """``AppPaths`` (and optional settings) as the JSON string Rust expects.

    Path fields become strings; booleans stay booleans so ``AppPaths``
    deserializes on the Rust side. ``settings`` is embedded under its own key
    and is only read where the caller needs it (for example ``tg_proxy_host``
    when a collection value is managed).
    """
    payload: dict[str, Any] = {}
    for item in dataclasses.fields(paths):
        value = getattr(paths, item.name)
        payload[item.name] = value if isinstance(value, bool) else str(value)
    # The collection layer must read the same runtime pack the Python
    # `FilesManager` uses (`platform.RUNTIME_PACK`). Additive key: older Rust
    # builds ignore it and fall back to the Windows pack.
    try:
        from zapret_zen.services.platform_compat import RUNTIME_PACK

        payload["runtime_pack"] = str(RUNTIME_PACK)
    except Exception:  # noqa: BLE001 - paths serialization must not depend on it
        pass
    if settings:
        payload["settings"] = dict(settings)
    return json.dumps(payload, ensure_ascii=False)


def prepare_runtime(
    paths_json: str,
    settings_json: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Build the active runtime; returns the JSON plan or ``None`` on refusal."""
    return _invoke("prepare_runtime", (paths_json, settings_json), fallback)


def compose_command(
    paths_json: str,
    settings_json: str,
    script_name: str,
    dialect: str,
    options_json: str = "{}",
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Compile a zapret2 strategy into the JSON command plan.

    The plan contains ``executable``, ``argv``, ``capture`` and ``warnings``.
    ``None`` means the Rust path is disabled, the module is stale, or the call
    failed; the caller must use its Python implementation.
    """
    return _invoke(
        "compose_command",
        (paths_json, settings_json, str(script_name), str(dialect), options_json),
        fallback,
    )


def serialize_settings(settings: Any) -> str:
    """Serialize an ``AppSettings`` dataclass (or mapping) for the Rust core."""
    if dataclasses.is_dataclass(settings):
        payload = dataclasses.asdict(settings)
    elif isinstance(settings, Mapping):
        payload = dict(settings)
    else:
        payload = dict(vars(settings))
    return json.dumps(payload, ensure_ascii=False)


def read_collection(
    paths_json: str,
    kind: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> list[str] | None:
    """Layered collection values (``FilesManager.read_collection``)."""
    return _invoke("read_collection", (paths_json, str(kind)), fallback)


def write_collection(
    paths_json: str,
    kind: str,
    values: list[str],
    *,
    fallback: Callable[[], Any] | None = None,
) -> list[str] | None:
    """Replace a collection; returns the resulting values on success."""
    return _invoke("write_collection", (paths_json, str(kind), list(values)), fallback)


def add_collection_values(
    paths_json: str,
    kind: str,
    raw_text: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> list[str] | None:
    """Append raw text values; returns the resulting collection."""
    return _invoke(
        "add_collection_values", (paths_json, str(kind), str(raw_text)), fallback
    )


def remove_collection_value(
    paths_json: str,
    kind: str,
    value: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> list[str] | None:
    """Remove one value; returns the resulting collection."""
    return _invoke(
        "remove_collection_value", (paths_json, str(kind), str(value)), fallback
    )


def rebuild_materialized_collections(
    paths_json: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> bool | None:
    """Rebuild ``merged_runtime/_materialized_lists``; ``True`` on success."""
    return _invoke("rebuild_materialized_collections", (paths_json,), fallback)


# ---------------------------------------------------------------------------
# Domain facade: tg-ws-proxy, diagnostics, autotune, mods, updates
# ---------------------------------------------------------------------------


def tg_proxy_argv_json(
    settings_json: str,
    log_file: str | None = None,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """``tg-ws-proxy-rs`` argv as JSON: ``{secret, args, warnings}``.

    Mirrors ``tg_proxy::build_argv``. ``None`` means the Rust path is off, the
    module is stale, or the call failed; the caller must use its Python builder.
    """
    return _invoke("tg_proxy_argv_json", (str(settings_json), log_file), fallback)


def tg_proxy_connect_links(
    host: str,
    port: int,
    secret: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> list[str] | None:
    """``tg://proxy?…`` and ``https://t.me/…`` links with the ``dd`` prefix."""
    return _invoke(
        "tg_proxy_connect_links", (str(host), int(port), str(secret)), fallback
    )


def tg_proxy_normalize_secret(
    raw: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> tuple[str, str | None] | None:
    """Normalize a raw proxy secret; returns ``(secret, warning)``."""
    result = _invoke("tg_proxy_normalize_secret", (str(raw),), fallback)
    if result is None:
        return None
    secret, warning = result
    return str(secret), (str(warning) if warning is not None else None)


def diagnostics_aggregate_json(
    entries_json: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Fold ``(target, status)`` rows into the diagnostics aggregate JSON."""
    return _invoke("diagnostics_aggregate_json", (str(entries_json),), fallback)


def dns_presets_json(
    paths_json: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """DNS presets (base + enabled mods), built by `zen-core`."""
    return _invoke("dns_presets_json", (str(paths_json),), fallback)


def general_options_json(
    paths_json: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Selectable `general.bat` entries, built by `zen-core`."""
    return _invoke("general_options_json", (str(paths_json),), fallback)


def collections_is_managed(
    paths_json: str,
    kind: str,
    value: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> bool | None:
    """True when the collection value is app-managed (`FilesManager`)."""
    return _invoke(
        "collections_is_managed",
        (str(paths_json), str(kind), str(value)),
        fallback,
    )


def diagnostics_standard_targets_json(
    targets_text: str | None,
    selected_services_json: str = "[]",
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Standard diagnostic targets, parsed/filtered in Rust."""
    return _invoke(
        "diagnostics_standard_targets_json",
        (targets_text, str(selected_services_json)),
        fallback,
    )


def diagnostics_convert_target_json(
    name: str,
    value: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """One `targets.txt` row as a diagnostic target JSON object."""
    return _invoke(
        "diagnostics_convert_target_json",
        (str(name), str(value)),
        fallback,
    )


def diagnostics_build_result(
    aggregate_json: str,
    all_targets_json: str,
    ws_mode: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Diagnostics result object for one strategy run, as JSON."""
    return _invoke(
        "diagnostics_build_result",
        (str(aggregate_json), str(all_targets_json), str(ws_mode)),
        fallback,
    )


def compare_versions(
    left: str,
    right: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> int | None:
    """Return ``-1``, ``0`` or ``1`` when comparing two version strings."""
    result = _invoke("compare_versions", (str(left), str(right)), fallback)
    return None if result is None else int(result)


def autotune_decide_json(
    bridges_json: str,
    direct_json: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """``decide_tuning`` over bridge/direct probe rows, as JSON."""
    return _invoke(
        "autotune_decide_json", (str(bridges_json), str(direct_json)), fallback
    )


def mods_normalize_index_json(
    raw_json: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Normalize a raw mods index payload; entries as JSON."""
    return _invoke("mods_normalize_index_json", (str(raw_json),), fallback)


def mods_catalog_json() -> str:
    """Pinned Zapret-Mods catalog embedded in the Rust core (JSON)."""
    value = _invoke("mods_catalog_json", (), None)
    return str(value or "")


def mods_validate_relative_path(
    relative_path: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> bool | None:
    """``True`` for a safe mod-relative path, ``False`` for a rejected one.

    The native function returns ``()`` and raises on an invalid path, so the
    generic :func:`_invoke` cannot tell success from refusal; the check is done
    here explicitly. ``None`` (or the ``fallback`` result) when the Rust path is
    off or the module is stale.
    """
    if enabled():
        module = _native_module()
        function = getattr(module, "mods_validate_relative_path", None)
        if function is not None:
            try:
                function(str(relative_path))
                return True
            except Exception:  # noqa: BLE001 - отказ валидации = False, не падение UI
                return False
    if fallback is not None:
        return fallback()
    return None


def update_version_key(
    version: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> list[int] | None:
    """``_version_key(version)`` for release ordering."""
    result = _invoke("update_version_key", (str(version),), fallback)
    if result is None:
        return None
    return [int(part) for part in result]


def normalize_release_entries_json(
    payload_json: str,
    include_prerelease: bool = False,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Normalize GitHub release entries (``_normalize_release_entries``) as JSON."""
    return _invoke(
        "normalize_release_entries_json",
        (str(payload_json), bool(include_prerelease)),
        fallback,
    )


def check_updates_rows_json(
    current_version: str,
    app_release_json: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """``check_updates`` rows for the application, as JSON."""
    return _invoke(
        "check_updates_rows_json",
        (str(current_version), str(app_release_json)),
        fallback,
    )


# ---------------------------------------------------------------------------
# Install method / release asset helpers (updater)
# ---------------------------------------------------------------------------


def detect_install_method_json(
    install_root: str,
    executable: str,
    os_name: str = "linux",
    env_format: str = "",
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Installation method and self-update policy, as JSON."""
    return _invoke(
        "detect_install_method_json",
        (str(install_root), str(executable), str(os_name), str(env_format)),
        fallback,
    )


def select_release_asset_json(
    assets_json: str,
    method: str,
    arch: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Release asset matching the installation method and CPU, as JSON."""
    return _invoke(
        "select_release_asset_json",
        (str(assets_json), str(method), str(arch)),
        fallback,
    )


def expected_asset_name(
    method: str,
    arch: str,
    version: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Exact release asset name for the method, CPU and version."""
    return _invoke(
        "expected_asset_name", (str(method), str(arch), str(version)), fallback
    )


def parse_sha256sums(
    text: str,
    asset_name: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Digest for one asset in a `SHA256SUMS.txt` payload."""
    return _invoke("parse_sha256sums", (str(text), str(asset_name)), fallback)


def sha256_file(
    path: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """SHA-256 of a file, lower-case hex."""
    return _invoke("sha256_file", (str(path),), fallback)


def update_action_allowed(
    method: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> bool | None:
    """Whether the in-app updater may run for this installation method."""
    return _invoke("update_action_allowed", (str(method),), fallback)


def update_block_reason(
    method: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Why the in-app updater is blocked, or `None`."""
    return _invoke("update_block_reason", (str(method),), fallback)


def normalize_update_channel(
    value: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Normalize a settings channel to `stable` or `beta`."""
    return _invoke("normalize_update_channel", (str(value),), fallback)


def available_install_programs(
    *,
    fallback: Callable[[], Any] | None = None,
) -> list[str] | None:
    """Package-manager executables found on `PATH`."""
    result = _invoke("available_install_programs", (), fallback)
    if result is None:
        return None
    return [str(item) for item in result]


def package_install_commands_json(
    method: str,
    package_path: str,
    available: list[str],
    elevated: bool = True,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Privileged install command candidates, as JSON."""
    return _invoke(
        "package_install_commands_json",
        (str(method), str(package_path), [str(item) for item in available], bool(elevated)),
        fallback,
    )


def extract_tar_update_json(
    archive: str,
    destination: str,
    *,
    fallback: Callable[[], Any] | None = None,
) -> str | None:
    """Extract a release tar.gz safely; returns `{payload_root}` as JSON."""
    return _invoke(
        "extract_tar_update_json", (str(archive), str(destination)), fallback
    )


# ── Self-update pipeline (Rust `zen-supervisor`) ────────────────────────────


def app_update_context_json(
    method: str,
    install_root: str,
    executable: str,
    platform: str,
    arch: str,
    aur_package: str = "",
    elevation_tool: str = "",
    reason: str = "",
    install_root_writable: bool = False,
    is_elevated: bool = False,
) -> str | None:
    """Install context (method, arch, elevation, block reason) as JSON."""
    return _invoke(
        "app_update_context_json",
        (
            str(method),
            str(install_root),
            str(executable),
            str(platform),
            str(arch),
            str(aur_package),
            str(elevation_tool),
            str(reason),
            bool(install_root_writable),
            bool(is_elevated),
        ),
        None,
    )


def check_app_update_json(
    paths_json: str,
    current_version: str,
    method: str,
    arch: str,
    update_branch: str = "",
    force: bool = False,
) -> str | None:
    """Release check through the mirror registry, as JSON."""
    return _invoke(
        "check_app_update_json",
        (
            str(paths_json),
            str(current_version),
            str(method),
            str(arch),
            str(update_branch),
            bool(force),
        ),
        None,
    )


def prepare_app_update_json(
    paths_json: str,
    release_json: str,
    method: str,
    arch: str,
    progress: Callable[..., Any] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> str | None:
    """Download, verify and unpack the release asset, as JSON."""
    args = (str(paths_json), str(release_json), str(method), str(arch))
    if enabled():
        module = _native_module()
        function = getattr(module, "prepare_app_update_json", None)
        if function is None:
            raise RuntimeError(
                "Нативное ядро не экспортирует `prepare_app_update_json`. Пересоберите модуль: "
                "`VIRTUAL_ENV=$PWD/.venv maturin develop --release "
                "--manifest-path core-rs/crates/zen-py/Cargo.toml`."
            )
        try:
            return function(*args, progress, is_cancelled)
        except TypeError:
            if progress is None and is_cancelled is None:
                raise
            # Older native core has no progress/cancel callbacks.
            return function(*args)
    return None


def prepare_local_update_json(
    paths_json: str,
    update_path: str,
    method: str,
) -> str | None:
    """Validate a user-selected update package, as JSON."""
    return _invoke(
        "prepare_local_update_json",
        (str(paths_json), str(update_path), str(method)),
        None,
    )


def stage_prepared_update_json(paths_json: str, prepared_json: str) -> str | None:
    """Move a prepared payload into `cache/pending_update`."""
    return _invoke(
        "stage_prepared_update_json", (str(paths_json), str(prepared_json)), None
    )


def staged_update_info_json(
    paths_json: str, staging_supported: bool = True
) -> str | None:
    """Manifest of a valid staged payload, or `None`."""
    return _invoke(
        "staged_update_info_json",
        (str(paths_json), bool(staging_supported)),
        None,
    )


def consume_staged_update_json(
    paths_json: str, staging_supported: bool = True
) -> str | None:
    """Valid staged payload, otherwise clear the staging."""
    return _invoke(
        "consume_staged_update_json",
        (str(paths_json), bool(staging_supported)),
        None,
    )


def discard_staged_update(paths_json: str) -> None:
    """Delete `cache/pending_update`."""
    _invoke("discard_staged_update", (str(paths_json),), None)


def launch_app_update_json(
    paths_json: str,
    prepared_json: str,
    parent_pid: int,
    launch_exe: str,
    elevated: bool,
) -> str | None:
    """Start the platform updater for a prepared payload."""
    return _invoke(
        "launch_app_update_json",
        (
            str(paths_json),
            str(prepared_json),
            int(parent_pid),
            str(launch_exe),
            bool(elevated),
        ),
        None,
    )


def evaluate_startup_update_state(
    paths_json: str, packaged: bool, parent_pid: int
) -> str | None:
    """`continue` or `rollback` for the startup update state machine."""
    return _invoke(
        "evaluate_startup_update_state",
        (str(paths_json), bool(packaged), int(parent_pid)),
        None,
    )


def confirm_launch_healthy(paths_json: str) -> None:
    """Mark the post-update start as healthy."""
    _invoke("confirm_launch_healthy", (str(paths_json),), None)


def start_manual_rollback(
    paths_json: str, backup_id: str, packaged: bool, parent_pid: int
) -> bool | None:
    """Spawn the external rollback script for one backup."""
    return _invoke(
        "start_manual_rollback",
        (str(paths_json), str(backup_id), bool(packaged), int(parent_pid)),
        None,
    )


def read_update_state_json(paths_json: str) -> str | None:
    """`update_state.json` as JSON."""
    return _invoke("read_update_state_json", (str(paths_json),), None)


def write_update_state_json(paths_json: str, fields_json: str) -> str | None:
    """Merge fields into `update_state.json` and stamp `updated_at`."""
    return _invoke(
        "write_update_state_json", (str(paths_json), str(fields_json)), None
    )


def clear_update_state(paths_json: str) -> None:
    """Delete `update_state.json`."""
    _invoke("clear_update_state", (str(paths_json),), None)


def clear_failed_update_state(paths_json: str) -> None:
    """Drop only `rolled_back`/`unhealthy` phases."""
    _invoke("clear_failed_update_state", (str(paths_json),), None)


def record_installed_build_stamp(paths_json: str, packaged: bool) -> None:
    """Persist when the running build was applied."""
    _invoke("record_installed_build_stamp", (str(paths_json), bool(packaged)), None)


def create_update_backup_json(
    paths_json: str, packaged: bool, version_from: str
) -> str | None:
    """Create an update backup, returning its metadata as JSON."""
    return _invoke(
        "create_update_backup_json",
        (str(paths_json), bool(packaged), str(version_from)),
        None,
    )


def list_update_backups_json(paths_json: str) -> str | None:
    """All update backups, newest first, as JSON."""
    return _invoke("list_update_backups_json", (str(paths_json),), None)


def get_update_backup_json(paths_json: str, backup_id: str) -> str | None:
    """One update backup's metadata as JSON."""
    return _invoke(
        "get_update_backup_json", (str(paths_json), str(backup_id)), None
    )


def prune_update_backups(paths_json: str, keep_count: int) -> int | None:
    """Keep the newest `keep_count` backups."""
    return _invoke(
        "prune_update_backups", (str(paths_json), int(keep_count)), None
    )


def estimate_update_backups_size(paths_json: str, keep_count: int) -> int | None:
    """Estimated total size of `keep_count` backups."""
    return _invoke(
        "estimate_update_backups_size", (str(paths_json), int(keep_count)), None
    )


def restore_update_backup(
    paths_json: str, packaged: bool, backup_id: str
) -> bool | None:
    """Restore a backup payload over the installation directory."""
    return _invoke(
        "restore_update_backup",
        (str(paths_json), bool(packaged), str(backup_id)),
        None,
    )


# ---------------------------------------------------------------------------
# macOS host networking backend (Step 2)
# ---------------------------------------------------------------------------


def _macos_network_call(name: str, *args: Any) -> Any:
    if not enabled():
        raise RuntimeError("Нативное ядро zapret_zen_core не найдено.")
    module = _native_module()
    function = getattr(module, name, None)
    if function is None:
        raise RuntimeError(
            f"Нативное ядро не экспортирует `{name}`. Пересоберите модуль."
        )
    try:
        return function(*args)
    except Exception as error:  # noqa: BLE001 - normalize native error for UI
        raise RuntimeError(str(error)) from error


def macos_network_status() -> tuple[dict[str, Any] | None, str]:
    """macOS host networking status; returns ``(payload, error)``.

    Never raises: startup and diagnostics need to surface a missing native
    core or a backend failure as a clear error instead of crashing.
    """
    try:
        raw = _macos_network_call("macos_network_status_json")
        if isinstance(raw, str):
            value = json.loads(raw)
        elif isinstance(raw, Mapping):
            value = dict(raw)
        else:
            value = None
        if isinstance(value, dict):
            return value, ""
        return None, "macOS network status returned an invalid payload"
    except Exception as error:  # noqa: BLE001
        return None, str(error)


def macos_dns_snapshot_json() -> str:
    return str(_macos_network_call("macos_dns_snapshot_json"))


def macos_dns_apply_json(snapshot_json: str, ipv4_json: str, ipv6_json: str) -> None:
    _macos_network_call("macos_dns_apply_json", str(snapshot_json), str(ipv4_json), str(ipv6_json))


def macos_dns_restore_json(snapshot_json: str) -> None:
    _macos_network_call("macos_dns_restore_json", str(snapshot_json))


def macos_dns_reset() -> None:
    _macos_network_call("macos_dns_reset")


def macos_dns_flush_cache() -> None:
    _macos_network_call("macos_dns_flush_cache")
