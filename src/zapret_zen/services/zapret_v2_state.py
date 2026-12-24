from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

GAME_FILTER_MODES: tuple[str, ...] = ("disabled", "tcp", "udp", "all")
DEFAULT_GAME_FILTER_RANGE = "1024-65535"
GAME_FILTER_PLACEHOLDER = "12"

# Граница «app-level режим → ядро zapret2». В настройках и профилях живёт
# историческое имя ``tcpudp`` (так он подписан в UI), а winws2 (``mode=`` в
# utils/game_filter.enabled) понимает только ``all``. Преобразование делается
# здесь и только здесь: normalize_game_filter_mode() приводит любое из двух
# написаний к ядровому ``all``, settings_game_filter_mode() — обратно к
# app-level, чтобы settings.json и сравнения снапшотов не считались изменением.
CORE_GAME_FILTER_MODES: tuple[str, ...] = ("disabled", "tcp", "udp", "all")
APP_GAME_FILTER_MODES: tuple[str, ...] = ("disabled", "tcp", "udp", "tcpudp")
CORE_TO_APP_GAME_FILTER_MODE: dict[str, str] = {
    "all": "tcpudp",
    "tcpudp": "tcpudp",
    "tcp": "tcp",
    "udp": "udp",
    "disabled": "disabled",
}

YOUTUBE_WS_MODES: tuple[str, ...] = ("disabled", "ws-fake", "ws-disorder", "ws-disorder2")
DEFAULT_YOUTUBE_WS_MODE = "ws-disorder"
YOUTUBE_WS_FILENAME = "youtube_ws.enabled"

_PORT_ITEM_RE = re.compile(r"^\d{1,5}(?:-\d{1,5})?$")
_WS_FILE_LINE_RE = re.compile(r"^mode=([a-z][a-z0-9-]*)$")

YOUTUBE_WS_OPTIONS: tuple[str, ...] = (
    "--wf-tcp-empty=1",
    "--ipcache-hostname=1",
    r'--lua-init=@"..\lua\wssize-compensate.lua"',
    r'--lua-init=@"..\lua\wssize-retry.lua"',
)

YOUTUBE_WS_PROFILE_HEAD: tuple[str, ...] = (
    "--name=GooglevideoWS",
    "--filter-tcp=443",
    "--hostlist-domains=googlevideo.com",
    "--payload=all",
    "--in-range=-s1",
    "--lua-desync=wssize_first_retry",
    "--lua-desync=wssize_compensate",
    "--in-range=x",
    "--lua-desync=wssize:wsize=1:scale=1",
    "--payload=tls_client_hello",
)

WS_FAKE_ACTIONS: tuple[str, ...] = (
    "--lua-desync=fake:blob=gz:tcp_seq=-10000:tcp_ack=-66000:ip_id=zero:repeats=5",
    "--lua-desync=multidisorder:pos=1,midsld:ip_id=zero",
)
WS_DISORDER_ACTIONS: tuple[str, ...] = ("--lua-desync=multidisorder:pos=1,midsld-1:ip_id=zero",)
WS_DISORDER2_ACTIONS: tuple[str, ...] = (
    "--lua-desync=multidisorder:pos=1,sld+2,midsld+2,endhost-3:ip_id=zero",
)

WS_FAKE_EXTRA: tuple[str, ...] = ("--blob=gz:0x00000000",)

# Тест v1, который в upstream v2 с включённым Youtube WS может давать ложный
# статус (так указано в релиз-нотах zapret-discord-youtube 2.0.0). Хост и имя
# совпадают с utils/targets.txt; при активном WS этот результат считается
# информационным и не участвует в ранжировании стратегий.
YOUTUBE_REDIRECT_TARGET_NAME = "YouTubeVideoRedirect"
YOUTUBE_REDIRECT_HOST = "redirector.googlevideo.com"


def is_youtube_redirect_target(name: str | None, host: str | None = None) -> bool:
    target_name = str(name or "").strip().lower()
    target_host = str(host or "").strip().lower().lstrip(".")
    if target_name == YOUTUBE_REDIRECT_TARGET_NAME.lower():
        return True
    return bool(target_host) and target_host == YOUTUBE_REDIRECT_HOST


def youtube_ws_signature(mode: str | None) -> tuple[bool, str]:
    """Пара (включён ли WS, нормализованный режим) для сравнения результатов.

    Попадает в результаты диагностики как ``youtube_ws_mode``/``youtube_ws_active``,
    чтобы UI мог показать режим, а автовыбор — пропустить несовместимые замеры.
    """
    normalized = normalize_youtube_ws_mode(mode)
    return (normalized != "disabled", normalized)

@dataclass(frozen=True, slots=True)
class YoutubeWsModeSpec:
    actions: tuple[str, ...]
    extra_options: tuple[str, ...]


YOUTUBE_WS_SPECS: dict[str, YoutubeWsModeSpec] = {
    "ws-fake": YoutubeWsModeSpec(actions=WS_FAKE_ACTIONS, extra_options=WS_FAKE_EXTRA),
    "ws-disorder": YoutubeWsModeSpec(actions=WS_DISORDER_ACTIONS, extra_options=()),
    "ws-disorder2": YoutubeWsModeSpec(actions=WS_DISORDER2_ACTIONS, extra_options=()),
}


def normalize_game_filter_mode(mode: str | None) -> str:
    """Привести режим игрового фильтра к ядровому написанию zapret2.

    ``tcpudp`` (app-level) и ``all`` (ядро) — одно и то же, результатом всегда
    ``all``; неизвестное значение трактуется как ``disabled``.
    """
    normalized = str(mode or "").strip().lower()
    if normalized in {"all", "tcpudp"}:
        return "all"
    if normalized in {"tcp", "udp"}:
        return normalized
    return "disabled"


def settings_game_filter_mode(mode: str | None) -> str:
    """Ядровый режим → app-level для settings.json/профилей (``all`` → ``tcpudp``).

    Идемпотентна: ``settings_game_filter_mode(settings_game_filter_mode(x))`` даёт
    тот же результат, поэтому её можно применять к значениям на любом слое.
    """
    normalized = str(mode or "").strip().lower()
    return CORE_TO_APP_GAME_FILTER_MODE.get(normalized, "disabled")


def validate_port_ranges(value: str | None) -> str | None:
    text = re.sub(r"\s+", "", str(value or ""))
    if text:
        text = text.replace(";", ",")
    if not text:
        return None
    for item in text.split(","):
        if not _PORT_ITEM_RE.match(item):
            return None
        if "-" in item:
            left, right = item.split("-", 1)
            start, end = int(left), int(right)
        else:
            start = end = int(item)
        if start < 1 or end > 65535 or start > end:
            return None
    return text


def parse_game_filter(text: str | None) -> tuple[str, str, str]:
    mode = "disabled"
    tcp_range = DEFAULT_GAME_FILTER_RANGE
    udp_range = DEFAULT_GAME_FILTER_RANGE
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        value = value.strip()
        if key == "mode":
            mode = normalize_game_filter_mode(value)
        elif key in {"all", "tcpudp"}:
            mode = "all"
        elif key == "tcp":
            if not value:
                mode = "tcp"
            else:
                validated = validate_port_ranges(value)
                if validated:
                    tcp_range = validated
        elif key == "udp":
            if not value:
                mode = "udp"
            else:
                validated = validate_port_ranges(value)
                if validated:
                    udp_range = validated
    return mode, tcp_range, udp_range


def build_game_filter_text(mode: str, tcp: str | None = None, udp: str | None = None) -> str:
    normalized = normalize_game_filter_mode(mode)
    tcp_range = validate_port_ranges(tcp) or DEFAULT_GAME_FILTER_RANGE
    udp_range = validate_port_ranges(udp) or DEFAULT_GAME_FILTER_RANGE
    return f"mode={normalized}\ntcp={tcp_range}\nudp={udp_range}\n"


def game_filter_vars(
    mode: str,
    tcp: str | None = None,
    udp: str | None = None,
) -> tuple[str, str, str]:
    normalized = normalize_game_filter_mode(mode)
    tcp_range = validate_port_ranges(tcp) or DEFAULT_GAME_FILTER_RANGE
    udp_range = validate_port_ranges(udp) or DEFAULT_GAME_FILTER_RANGE
    if normalized == "all":
        return (tcp_range, tcp_range, udp_range)
    if normalized == "tcp":
        return (tcp_range, tcp_range, GAME_FILTER_PLACEHOLDER)
    if normalized == "udp":
        return (udp_range, GAME_FILTER_PLACEHOLDER, udp_range)
    return (GAME_FILTER_PLACEHOLDER, GAME_FILTER_PLACEHOLDER, GAME_FILTER_PLACEHOLDER)


def parse_youtube_ws_mode(text: str | None) -> str:
    requested = ""
    for raw in str(text or "").splitlines():
        match = _WS_FILE_LINE_RE.match(raw.strip())
        if match:
            requested = match.group(1)
    if requested in YOUTUBE_WS_MODES:
        return requested
    return DEFAULT_YOUTUBE_WS_MODE


def normalize_youtube_ws_mode(mode: str | None) -> str:
    """Привести значение режима Youtube WS к одному из поддерживаемых.

    upstream (service.bat) понимает только ``disabled``/``ws-fake``/
    ``ws-disorder``/``ws-disorder2``; всё остальное (пустое значение,
    неизвестная строка, ``None``) трактуется как режим по умолчанию —
    ``ws-disorder``, то есть Youtube WS включён.
    """
    normalized = str(mode or "").strip().lower()
    if normalized in YOUTUBE_WS_MODES:
        return normalized
    return DEFAULT_YOUTUBE_WS_MODE


def youtube_ws_active(mode: str | None) -> bool:
    """True, если Youtube WS реально добавляет профиль GooglevideoWS."""
    return normalize_youtube_ws_mode(mode) != "disabled"


def youtube_ws_effective(mode: str | None, *, posix: bool = False) -> bool:
    """True, если профиль GooglevideoWS реально применяется движком.

    ``nfqws2`` (POSIX) этот Windows-only профиль отбрасывает: он бы матчился
    раньше стратегийного TLS-desync для ``*.googlevideo.com``. Поэтому на POSIX
    даже включённый режим не меняет набор значимых таргетов — в частности,
    ``redirector.googlevideo.com`` нельзя исключать из целей подбора.
    """
    return youtube_ws_active(mode) and not posix


def ensure_youtube_ws_mode_file(path: Path, mode: str) -> bool:
    """Идемпотентно записать ``mode=<mode>`` в utils/youtube_ws.enabled.

    Возвращает True, если файл был создан или переписан. Повторный вызов с
    тем же режимом ничего не трогает (не обновляет mtime), поэтому функцию
    можно безопасно звать из любого места применения runtime-переключателей.
    """
    normalized = normalize_youtube_ws_mode(mode)
    desired = f"mode={normalized}\n"
    try:
        if path.exists() and path.read_text(encoding="utf-8", errors="ignore") == desired:
            return False
    except OSError:
        pass
    write_youtube_ws_mode(path, normalized)
    return True


def read_youtube_ws_mode(path: Path) -> str:
    if not path.exists():
        return DEFAULT_YOUTUBE_WS_MODE
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return DEFAULT_YOUTUBE_WS_MODE
    return parse_youtube_ws_mode(text)


def write_youtube_ws_mode(path: Path, mode: str) -> str:
    normalized = str(mode or "").strip().lower()
    if normalized not in YOUTUBE_WS_MODES:
        raise ValueError(f"Unsupported youtube ws mode: {mode!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"mode={normalized}\n", encoding="utf-8")
    return normalized


def resolve_youtube_ws_args(mode: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    normalized = str(mode or "").strip().lower()
    if normalized not in YOUTUBE_WS_SPECS:
        return ((), ())
    spec = YOUTUBE_WS_SPECS[normalized]
    options = (*YOUTUBE_WS_OPTIONS, *spec.extra_options)
    profile = (*YOUTUBE_WS_PROFILE_HEAD, *spec.actions, "--new")
    return (options, profile)
