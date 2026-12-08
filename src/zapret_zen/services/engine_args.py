"""Launch the zapret2 engine through an ``@command.args`` file.

The engine accepts ``@<config_file>`` as its only argument and reads the rest
of the command line from that file (newlines and tabs count as separators, the
file is split like a shell command line). That removes the Windows
``CreateProcess`` limit (~32767 characters) and the ``cmd`` limit (~8191),
which a composed routing command line can easily exceed.

Format: one argument per line, values containing whitespace, quotes or
backslashes are quoted. ``parse_args_file`` mirrors the engine's splitting for
tests and diagnostics.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Sequence

CONFIG_FILENAME = "command.args"

_SAFE_CHARS = set(
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789"
    "_./:=+,@%-"
)


def quote_arg(arg: str) -> str:
    """Quote one argument for the engine's ``wordexp``-based file parser."""
    if arg and all(char in _SAFE_CHARS for char in arg):
        return arg
    if "'" not in arg:
        return "'" + arg + "'"
    escaped = (
        arg.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
    )
    return '"' + escaped + '"'


def format_args_file(argv: Sequence[str]) -> str:
    """The file body: one quoted argument per line, trailing newline."""
    lines = [quote_arg(str(arg)) for arg in argv]
    return "\n".join(lines) + ("\n" if lines else "")


def parse_args_file(text: str) -> list[str]:
    """Split file content the way the engine does (whitespace + quotes)."""
    flattened = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return shlex.split(flattened, comments=False, posix=True)


def write_args_file(path: Path, argv: Sequence[str]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(format_args_file(argv), encoding="utf-8")
    return path


def build_launch_command(executable: str | Path, args_path: str | Path) -> list[str]:
    """``[exe, "@<absolute config path>"]`` — the only form the engine accepts."""
    return [str(executable), "@" + str(Path(args_path).resolve())]


def launch_via_file(
    command: Sequence[str],
    root: Path,
    *,
    filename: str = CONFIG_FILENAME,
) -> tuple[list[str], Path]:
    """Write ``command[1:]`` into ``root/<filename>`` and return the short argv."""
    if not command:
        raise ValueError("engine command is empty")
    args_path = write_args_file(Path(root) / filename, command[1:])
    return build_launch_command(command[0], args_path), args_path


def config_path(command: Sequence[str]) -> Path | None:
    """Path from ``[exe, "@file"]``, or ``None`` for an ordinary argv."""
    if len(command) >= 2 and str(command[1]).startswith("@"):
        return Path(str(command[1])[1:])
    return None


def expand_config_command(command: Sequence[str]) -> list[str]:
    """Full argv for parsing: ``[exe, "@file"]`` → ``[exe, *file tokens]``."""
    path = config_path(command)
    if path is None:
        return [str(arg) for arg in command]
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [str(arg) for arg in command]
    return [str(command[0]), *parse_args_file(text)]
