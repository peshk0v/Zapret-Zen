#!/usr/bin/env python3
"""Проверка лицензионных материалов Zapret Zen.

Офлайн, только стандартная библиотека. Завершается с ненулевым кодом, если
нарушено соответствующее обязательство:

1. отсутствует THIRD_PARTY_NOTICES.md, LICENSES/MIT.txt или LICENSE;
2. какая-то строка называет zapret2 лицензией MIT (не в отрицательной форме);
3. README.md не ссылается на THIRD_PARTY_NOTICES.md.

Запуск:  python scripts/check_licenses.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

REQUIRED_PATHS = [
    "THIRD_PARTY_NOTICES.md",
    "LICENSES/MIT.txt",
    "LICENSES/LGPL-3.0.txt",
    "LICENSES/GPL-3.0.txt",
    "LICENSE",
]

README = "README.md"
NOTICES = "THIRD_PARTY_NOTICES.md"

# Слова, которые указывают, что автор НЕ называет zapret2 MIT.
NEGATIONS = (
    "не ",
    "не называют",
    "не приписываем",
    "не является",
    "no license",
    "not mit",
    "no mit",
)

MIT_PATTERN = re.compile(r"\bMIT\b", re.IGNORECASE)
ZAPRET2_PATTERN = re.compile(r"zapret2", re.IGNORECASE)


def read_text(path: str) -> str:
    return (REPO_ROOT / path).read_text(encoding="utf-8")


def check_required_paths() -> list[str]:
    problems: list[str] = []
    for rel in REQUIRED_PATHS:
        if not (REPO_ROOT / rel).is_file():
            problems.append(f"отсутствует обязательный файл: {rel}")
    return problems


def check_zapret2_mit() -> list[str]:
    """Строка с zapret2 + MIT допустима, только если MIT в ней отрицается."""
    problems: list[str] = []
    if not (REPO_ROOT / NOTICES).is_file():
        return problems
    for lineno, line in enumerate(read_text(NOTICES).splitlines(), start=1):
        if not ZAPRET2_PATTERN.search(line) or not MIT_PATTERN.search(line):
            continue
        lowered = line.lower()
        if any(neg in lowered for neg in NEGATIONS):
            continue
        problems.append(
            f"{NOTICES}:{lineno}: строка называет zapret2 и MIT без отрицания: {line.strip()!r}"
        )
    return problems


def check_readme_link() -> list[str]:
    problems: list[str] = []
    if not (REPO_ROOT / README).is_file():
        return [f"отсутствует {README}"]
    text = read_text(README)
    if "THIRD_PARTY_NOTICES.md" not in text:
        problems.append(f"{README}: нет ссылки на THIRD_PARTY_NOTICES.md")
    return problems


def main() -> int:
    problems: list[str] = []
    problems += check_required_paths()
    problems += check_zapret2_mit()
    problems += check_readme_link()

    if problems:
        print("Лицензионная проверка НЕ прошла:")
        for item in problems:
            print(f"  - {item}")
        return 1

    print("OK: лицензионные материалы на месте, zapret2 не назван MIT, README ссылается на THIRD_PARTY_NOTICES.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
