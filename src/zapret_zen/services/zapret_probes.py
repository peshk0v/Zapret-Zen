from __future__ import annotations

import shutil
import sys
import subprocess
from typing import Any, Callable, Iterable

from zapret_zen.services import core_bridge
from zapret_zen.services.zapret_v2_state import (
    YOUTUBE_REDIRECT_TARGET_NAME,
    is_youtube_redirect_target as _is_redirect_host_or_name,
    youtube_ws_active,
    youtube_ws_effective,
)

# ---------------------------------------------------------------------------
# Проверка таргетов диагностики (общая для одиночного и пакетного прогона)
# ---------------------------------------------------------------------------
#
# Статусы отдельного таргета:
#   ok        — проба прошла;
#   blocked   — явный HTTP 451;
#   failed    — проба не прошла;
#   info      — проба ПРОШЛА, но результат считается информационным и не
#               участвует в ранжировании (см. ниже);
#   skipped   — информационная проба не выполнялась (замена WS-сигналом).
#
# Правило для YouTubeVideoRedirect при включённом Youtube WS:
#   В zapret-discord-youtube v2.0.0 с активным Youtube WS добавляется отдельный
#   профиль GooglevideoWS; из-за этого тест v1 на redirector.googlevideo.com
#   может показывать неверный (в том числе ложный отрицательный) статус.
#   Поэтому при youtube_ws_mode != "disabled" его провал НЕ валит стратегию и
#   НЕ уменьшает passed_targets: одиночная и пакетная диагностика сравнивают
#   стратегии на одном и том же наборе значимых таргетов, а youtube-сигналом
#   служит реальная загрузка видео с googlevideo (range GET через curl).
#   При выключенном WS всё работает как раньше — таргет значимый.

YOUTUBE_REDIRECT_TARGET_LABEL = YOUTUBE_REDIRECT_TARGET_NAME

# Стабильный публичный эндпоинт гуглвидео, редирект на ближайший rrN-сервер.
# Проверяем только транспорт (DNS/TCP/TLS) и отсутствие 4xx/5xx: всё, что
# «соединилось и не дало 404/403» — считаем рабочим видео-каналом.
# Заменяйте только на реальный media-URL, если понадобится более строгая проба.
YOUTUBE_WS_PROBE_URL = "https://redirector.googlevideo.com/report_mapping"
YOUTUBE_WS_PROBE_RANGE = "0-65535"

_RUST_UNSET = object()


def is_youtube_redirect_target(target: dict[str, Any]) -> bool:
    """Тот же тест v1 YouTubeVideoRedirect (имя из targets.txt либо хост)."""
    return _is_redirect_host_or_name(
        str(target.get("name", "")),
        str(target.get("host", "")),
    )


def _target_label(target: dict[str, Any]) -> str:
    return str(target.get("name") or target.get("host") or target.get("url") or "").strip()


def is_informational_target(target: dict[str, Any], ws_active: bool) -> bool:
    """Информационный таргет — проверяем, но не ранжируем."""
    return bool(ws_active) and is_youtube_redirect_target(target)


def evaluate_target_results(
    entries: Iterable[tuple[dict[str, Any], str]]
    | Iterable[tuple[dict[str, Any], str, float | None]],
) -> dict[str, Any]:
    """Свести результаты проб в структуру общего результата диагностики.

    entries — пары (target, raw_status) или тройки (target, raw_status,
    latency_ms), где raw_status — ok/failed/blocked/skipped. Чистая функция:
    без I/O, порядок имён в списках сохраняется. ``target_results`` нужен
    умному автоподбору: он строит матрицу «стратегия × домен».
    """
    passed = 0
    failed: list[str] = []
    blocked: list[str] = []
    skipped: list[str] = []
    info: list[dict[str, Any]] = []
    target_results: list[dict[str, Any]] = []
    for entry in entries:
        target, raw_status = entry[0], entry[1]
        latency = entry[2] if len(entry) > 2 else None
        label = _target_label(target)
        host = str(target.get("host", "") or "")
        if bool(target.get("informational")):
            # Информационный таргет: фиксируем правду, но не ранжируем.
            info.append({"name": label, "status": str(raw_status or "unchecked"), "informational": True})
            continue
        target_results.append(
            {
                "name": label,
                "host": host,
                "type": str(target.get("type", "") or ""),
                "status": str(raw_status or "failed"),
                "latency_ms": latency,
            }
        )
        if str(target.get("type", "")) == "ws-probe" and str(raw_status) == "skipped":
            skipped.append(label)
            continue
        if raw_status == "ok":
            passed += 1
        elif raw_status == "blocked":
            blocked.append(label)
        else:
            failed.append(label)
    return {
        "passed_targets": passed,
        "failed_targets": failed,
        "blocked_targets": blocked,
        "skipped_targets": skipped,
        "informational_targets": info,
        "target_results": target_results,
    }


def build_result(
    aggregated: dict[str, Any],
    *,
    all_targets: list[dict[str, Any]],
    ws_mode: str,
    posix: bool = False,
) -> dict[str, Any]:
    """Дополнить агрегированные счётчики полями для статуса стратегии."""
    passed = int(aggregated.get("passed_targets", 0))
    failed = list(aggregated.get("failed_targets", []) or [])
    blocked = list(aggregated.get("blocked_targets", []) or [])
    meaningful = sum(1 for t in all_targets if not bool(t.get("informational")))
    status = "error" if (failed or blocked) else "ok"
    error_parts: list[str] = []
    if failed:
        error_parts.append(f"failed targets: {', '.join(failed[:6])}")
    if blocked:
        error_parts.append(f"explicitly blocked (HTTP 451): {', '.join(blocked[:6])}")
    return {
        "status": status,
        "error": "; ".join(error_parts),
        "passed_targets": passed,
        "total_targets": meaningful,
        "failed_targets": failed,
        "blocked_targets": blocked,
        "skipped_targets": list(aggregated.get("skipped_targets", []) or []),
        "informational_targets": list(aggregated.get("informational_targets", []) or []),
        "target_results": list(aggregated.get("target_results", []) or []),
        "youtube_ws_mode": ws_mode,
        "youtube_ws_active": youtube_ws_effective(ws_mode, posix=posix),
    }


def youtube_ws_probe_status(
    url: str = YOUTUBE_WS_PROBE_URL,
    *,
    run_quiet: Callable[[list[str]], Any] | None = None,
    byte_range: str = YOUTUBE_WS_PROBE_RANGE,
) -> str:
    """WS-aware сигнал «видео грузится»: range GET на googlevideo.

    Возвращает:
      ok       — TCP/TLS есть, ответ < 400 (в т.ч. 200/206/3xx);
      blocked  — явный 451 (блокировка по закону, отличается от антифрод);
      failed   — нет соединения/TLS (curl exit 5/6/7/28/35/60) или 4xx/5xx;
      skipped  — curl недоступен или тест невозможен (не валим стратегию).
    Зависимость здесь только curl — он уже используется в diagnostics.
    """
    if run_quiet is None and core_bridge.enabled():
        native = core_bridge.probe_youtube_ws(url, fallback=lambda: _RUST_UNSET)
        if native is not _RUST_UNSET and isinstance(native, str):
            return native
    curl = (shutil.which("curl.exe") or shutil.which("curl")) if sys.platform.startswith("win") else shutil.which("curl")
    if not curl:
        return "skipped"
    runner = run_quiet or _default_run_quiet
    cmd = [
        curl, "-sS", "-L", "-r", byte_range,
        "--connect-timeout", "2", "-m", "5",
        "-o", "NUL" if sys.platform.startswith("win") else "/dev/null", "-w", "%{http_code}", url,
    ]
    # start-range не нужен — не зависим от версии curl.
    try:
        proc = runner(cmd)
    except Exception:
        return "skipped"
    code_text = (getattr(proc, "stdout", "") or "").strip()
    try:
        code = int(code_text) if code_text and code_text.isdigit() else 0
    except ValueError:
        code = 0
    if code == 451:
        return "blocked"
    if 200 <= code < 400:
        return "ok"
    if code >= 400:
        return "failed"
    return "failed"


def _default_run_quiet(cmd: list[str]) -> Any:
    return subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=10)


_YOUTUBE_HINT_SUFFIXES = (
    "youtube.com",
    "youtu.be",
    "googlevideo.com",
    "ytimg.com",
)


def is_youtube_related_target(target: dict[str, Any]) -> bool:
    """Таргет относится к YouTube/видео-CDN (по имени или хосту)."""
    name = str(target.get("name", "") or "").lower()
    host = str(target.get("host", "") or "").lower().lstrip(".")
    if "youtube" in name or "googlevideo" in name:
        return True
    if is_youtube_redirect_target(target):
        return True
    return any(
        host == suffix or host.endswith("." + suffix)
        for suffix in _YOUTUBE_HINT_SUFFIXES
    )


def apply_youtube_ws_signal(
    targets: list[dict[str, Any]],
    *,
    ws_mode: str,
    probe: Callable[[], str] | None = None,
    posix: bool = False,
) -> list[dict[str, Any]]:
    """Подготовить копию таргетов с признаком информационности и WS-сигналом.

    При реально активном GooglevideoWS (Windows и режим != disabled):
      * YouTubeVideoRedirect помечается informational=True (его результат
        влияет только на info, не на passed/failed);
      * видеопроба на googlevideo добавляется как самостоятельный таргет
        (YouTubeVideoLoad, type=ws-probe, informational=False) — именно он
        валит/пропускает стратегию по YouTube.

    Видеопроба добавляется и без WS: короткий HTTP/204 на странице YouTube не
    доказывает, что реально грузится видео с googlevideo, поэтому стратегия
    (например, game filter) не должна считаться покрывающей YouTube только по
    короткому тесту. На POSIX GooglevideoWS всё равно отбрасывается, поэтому
    ``YouTubeVideoRedirect`` остаётся значимым таргетом.
    """
    prepared: list[dict[str, Any]] = []
    ws_active = youtube_ws_effective(ws_mode, posix=posix)
    has_probe_target = False
    has_youtube_target = False
    for target in targets:
        copy = dict(target)
        if ws_active and is_youtube_redirect_target(copy):
            copy["informational"] = True
        if str(copy.get("type", "")) == "ws-probe":
            has_probe_target = True
            copy["informational"] = False
        if is_youtube_related_target(copy):
            has_youtube_target = True
        prepared.append(copy)
    if not has_probe_target and (ws_active or has_youtube_target):
        prepared.append(
            {
                "name": "YouTubeVideoLoad",
                "type": "ws-probe",
                "url": YOUTUBE_WS_PROBE_URL,
                "informational": False,
            }
        )
    return prepared


def probe_target(
    target: dict[str, Any],
    *,
    check_target: Callable[[dict[str, Any]], str],
    ws_probe: Callable[[], str],
) -> str:
    """Запустить нужную пробу для таргета, вернуть raw-статус."""
    if str(target.get("type", "")) == "ws-probe":
        return ws_probe()
    return check_target(target)


