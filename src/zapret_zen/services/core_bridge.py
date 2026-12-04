"""Мост к нативному ядру ``zapret_zen_core``.

Модуль импортируется лениво и никогда не пробрасывает ``ImportError`` наружу:
пока Rust-ядро не собрано, :func:`available` возвращает ``False``, а обёртки
возвращают ``None`` либо результат переданного ``fallback``. Благодаря этому
импорт безопасен и в собранном, и в «чистом» окружении.

Rust-путь разрешается переменной окружения ``ZAPRET_ZEN_CORE=rust``; без неё
работает Python-реализация (``docs/rust-core-migration.md``, раздел 5). Сама
проверка доступности модуля от флага не зависит — его печатает ``version()``.
"""

from __future__ import annotations

import copy
import dataclasses
import importlib
import json
import os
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
    """Разрешён ли Rust-путь: флаг ``ZAPRET_ZEN_CORE=rust`` и собранный модуль."""
    if os.environ.get(ENV_FLAG, "").strip().lower() != RUST_VALUE:
        return False
    return available()


def _invoke(
    name: str,
    args: tuple[Any, ...],
    fallback: Callable[[], Any] | None,
) -> Any:
    """Вызвать функцию нативного модуля; при любой проблеме — fallback."""
    if enabled():
        module = _native_module()
        function = getattr(module, name, None)
        if function is not None:
            try:
                return function(*args)
            except Exception:  # noqa: BLE001 - паритет важнее падения UI
                pass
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
