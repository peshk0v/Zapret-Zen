"""Асинхронный запуск .cmd-лаунчеров внешних скриптов апдейта/отката.

Windows-хелпер: стартует ``cmd /c`` с pre-quoted командной строкой.
``subprocess.Popen`` со списком аргументов не ставит кавычки, если в пути
нет пробела, — но в ``%TEMP%`` и в каталоге установки пользователей бывают
круглые скобки (например ``C:\\Users\\7IMS(A~1\\...``, ``7ims (admin)``).
``cmd /c C:\\Users\\7IMS(A~1\\...cmd`` читает ``(`` как группирующий символ
и падает («'C:\\Users\\7IMS' is not recognized»), и скрипт обновления/отката
никогда не запускается. Поэтому строим готовую командную строку с кавычками.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def _startupinfo():
    if not sys.platform.startswith("win"):
        return None
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0
    return info


def launch_detached_cmd(launcher_path: Path, cwd: str) -> None:
    """Запустить ``cmd.exe /c "…launcher.cmd"``, экранируя скобки/пробелы."""
    subprocess.Popen(
        f'cmd.exe /c ""{launcher_path}""',
        creationflags=(
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        ),
        startupinfo=_startupinfo(),
        cwd=cwd,
    )