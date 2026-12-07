from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from . import core_bridge
from .platform_compat import ENGINE_EXE

# Ядро zapret2. v1-бинарник winws.exe сюда не входит намеренно: разбор стратегии
# — это функциональный путь запуска, и v1 там больше не поддерживается. Остатки
# старого ядра вычищаются только в очистке (uninstall/update/stop).
WINWS2_EXE = ENGINE_EXE
_ZAPRET_REFERENCE_EXES = ("winws2.exe", "nfqws2")

_VAR_RE = re.compile(r"%~dp0|%~n0|%~?[A-Za-z0-9_]+%")
_QUOTED_TOKEN_RE = re.compile(r'(?:[^\s"]+|"[^"]*")+')


@dataclass(frozen=True, slots=True)
class StrategyCommand:
    argv: list[str] = field(default_factory=list)
    exe_name: str = WINWS2_EXE


def split_quoted(text: str) -> list[str]:
    tokens: list[str] = []
    current: list[str] = []
    in_quotes = False
    for char in text:
        if char == '"':
            in_quotes = not in_quotes
            continue
        if not in_quotes and char in " \t\r\n":
            if current:
                tokens.append("".join(current))
                current = []
            continue
        current.append(char)
    if current:
        tokens.append("".join(current))
    return tokens


def read_strategy_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def iter_logical_lines(text: str) -> list[str]:
    logical: list[str] = []
    current: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("::") or line.lower().startswith("rem "):
            continue
        if line.endswith("^"):
            current.append(line[:-1].rstrip())
            continue
        current.append(line)
        logical.append(" ".join(part for part in current if part).strip())
        current = []
    if current:
        logical.append(" ".join(part for part in current if part).strip())
    return [line for line in logical if line]


def find_strategy_argv(tokens: list[str]) -> int | None:
    """Индекс токена с именем winws2.exe в строке запуска.

    Токен — это раскрытый ``"%BIN%winws2.exe"``, поэтому он почти всегда
    содержит полный путь (``C:\\...\\bin\\winws2.exe``) либо ещё нераскрытые
    переменные (``%BIN%winws2.exe``). Сравниваем по базовому имени, а также
    допускаем нераскрытый ``%BIN%``-префикс.
    """
    for index, token in enumerate(tokens):
        lowered = token.lower()
        for exe in _ZAPRET_REFERENCE_EXES:
            if lowered == exe:
                return index
            if lowered.endswith(exe) and (
                lowered[len(lowered) - len(exe) - 1] in ("\\", "/")
                or lowered.startswith("%")
            ):
                return index
    return None


def _expand(text: str, variables: Mapping[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        key = match.group(0)
        if key in variables:
            return variables[key]
        looking_up = key.strip("%").upper()
        for name, value in variables.items():
            if name.strip("%").upper() == looking_up:
                return value
        return match.group(0)

    return _VAR_RE.sub(replace, text)


def parse_strategy_text(text: str, variables: Mapping[str, str]) -> StrategyCommand | None:
    """Найти в .bat строку запуска winws2 и вернуть её аргументы.

    Сначала пробуем нативное ядро (``core_bridge``): он вернёт ``None``, если
    модуль не собран, флаг ``ZAPRET_ZEN_CORE=rust`` не выставлен или строки
    запуска нет. В этих случаях работает текущая Python-реализация, поэтому
    возвращаемый тип и поведение не меняются.
    """
    native_argv = core_bridge.parse_strategy(text, variables)
    if native_argv is not None:
        return StrategyCommand(argv=list(native_argv), exe_name=WINWS2_EXE)
    for line in iter_logical_lines(text):
        if not any(exe in line.lower() for exe in _ZAPRET_REFERENCE_EXES):
            continue
        expanded = _expand(line, variables)
        tokens = split_quoted(expanded)
        exe_idx = find_strategy_argv(tokens)
        if exe_idx is None:
            continue
        tail = [token for token in tokens[exe_idx + 1 :] if token != "^"]
        return StrategyCommand(argv=tail, exe_name=WINWS2_EXE)
    return None
