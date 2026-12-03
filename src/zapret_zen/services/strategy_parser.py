from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

WINWS2_EXE = "winws2.exe"
LEGACY_WINWS_EXE = "winws.exe"
STRATEGY_EXE_NAMES: tuple[str, ...] = (WINWS2_EXE, LEGACY_WINWS_EXE)

_VAR_RE = re.compile(r"%~?[A-Za-z0-9_]+%")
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


def find_strategy_argv(tokens: list[str]) -> tuple[int, str] | None:
    for index, token in enumerate(tokens):
        lowered = token.lower()
        for name in STRATEGY_EXE_NAMES:
            if lowered == name or lowered.endswith(os.sep + name) or lowered.endswith("/" + name):
                return index, name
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
    for line in iter_logical_lines(text):
        if not any(name in line.lower() for name in STRATEGY_EXE_NAMES):
            continue
        expanded = _expand(line, variables)
        tokens = split_quoted(expanded)
        located = find_strategy_argv(tokens)
        if located is None:
            continue
        exe_idx, exe_name = located
        tail = [token for token in tokens[exe_idx + 1 :] if token != "^"]
        return StrategyCommand(argv=tail, exe_name=exe_name)
    return None
