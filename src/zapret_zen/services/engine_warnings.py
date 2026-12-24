"""Классификация предупреждений компилятора команд движка.

Когда стратегия с Windows-аргументами переводится в диалект ``nfqws2``,
часть аргументов отбрасывается. Если потерян фильтр WinDivert
(``--wf-raw-part``) или другой Windows-only аргумент, стратегия больше не
покрывает заявленные цели так, как задумано в пресете, и не должна считаться
полностью рабочей при оценке и умном подборе.

Предупреждение о отброшенном Youtube WS намеренно не считается потерей:
GooglevideoWS отбрасывается на POSIX штатно (см. ``youtube_ws_effective``),
иначе любая стратегия на Linux с включённым WS-режимом становилась бы
деградированной.
"""

from __future__ import annotations

from typing import Iterable

# Предупреждения Rust-диалекта о реально потерянном Windows-аргументе.
_WINDOWS_ONLY_MARKERS = (
    "--wf-raw-part",
    "Windows-only argument dropped for nfqws2",
)
# Штатное отбрасывание WS-профиля на POSIX — не деградация стратегии.
_BENIGN_MARKERS = ("youtube ws mode",)


def is_windows_only_loss(warning: str) -> bool:
    """True, если предупреждение означает потерю Windows-only части команды."""
    text = str(warning or "")
    lowered = text.lower()
    if any(marker in lowered for marker in _BENIGN_MARKERS):
        return False
    return any(marker in text for marker in _WINDOWS_ONLY_MARKERS)


def windows_only_losses(warnings: Iterable[object] | None) -> tuple[str, ...]:
    """Отфильтровать предупреждения, существенные для оценки стратегии."""
    return tuple(
        str(warning)
        for warning in (warnings or ())
        if is_windows_only_loss(str(warning))
    )
