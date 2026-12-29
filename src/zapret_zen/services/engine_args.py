"""Launch the zapret2 engine, including a safe ``@command.args`` fallback.

The engine accepts ``@<config_file>`` as its **only** argument and reads the
rest of the command line from that file (newlines and tabs count as separators,
the file is split like a shell command line). That removes the Windows
``CreateProcess`` limit (~32767 characters) only when the file fits the
engine's hard 16380-byte limit; winws2 accepts a single config file and
replaces the whole argv with its contents.

Format: one argument per line, values containing whitespace, quotes or
backslashes are quoted. ``parse_args_file`` mirrors the engine's splitting for
tests and diagnostics.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import Sequence

CONFIG_FILENAME = "command.args"
# Conservative threshold below the Windows CreateProcess limit (32767).
WINDOWS_COMMAND_LINE_LIMIT = 32_000
# `MAX_CONFIG_FILE_SIZE` compiled into winws2/nfqws2 (0x3ffc).
ENGINE_CONFIG_MAX_BYTES = 16_380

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


def strip_verbatim_prefix(path: str) -> str:
    """Remove the Windows ``\\\\?\\`` prefix the engine cannot open."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[len("\\\\?\\UNC\\") :]
    if path.startswith("\\\\?\\"):
        return path[len("\\\\?\\") :]
    return path


def _plain_absolute_path(path: Path) -> Path:
    try:
        resolved = Path(path).resolve()
    except OSError:
        resolved = Path(path)
    text = strip_verbatim_prefix(str(resolved))
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    return Path(strip_verbatim_prefix(str(candidate)))


def _validate_config_size(path: Path, size: int) -> None:
    if size > ENGINE_CONFIG_MAX_BYTES:
        raise ValueError(
            f"engine command file {path} is too large: {size} bytes "
            f"(engine limit {ENGINE_CONFIG_MAX_BYTES} bytes)"
        )


def write_args_file(path: Path, argv: Sequence[str]) -> Path:
    path = Path(path)
    text = format_args_file(argv)
    payload = text.encode("utf-8")
    _validate_config_size(path, len(payload))
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temp.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    try:
        actual = path.stat().st_size
    except OSError:
        actual = -1
    if actual != len(payload):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise OSError(
            f"engine config file was not written completely: {path} "
            f"({actual} of {len(payload)} bytes)"
        )
    return path


def validate_args_file(path: Path) -> int:
    """Verify that a config file exists and is within the engine's limit."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"engine config path is not a file: {path}")
    size = path.stat().st_size
    _validate_config_size(path, size)
    return size


def _windows_quoted_len(arg: str) -> int:
    if arg and not any(char in arg for char in (' ', '\t', '"')):
        return len(arg)
    length = 2
    backslashes = 0
    for char in arg:
        if char == "\\":
            backslashes += 1
            length += 1
        elif char == '"':
            length += backslashes + 1
            backslashes = 0
        else:
            backslashes = 0
            length += 1
    return length + backslashes


def command_line_length(executable: str | Path, argv: Sequence[str]) -> int:
    """Estimated Windows command-line length including quoting overhead."""
    length = _windows_quoted_len(str(executable))
    for arg in argv:
        length += 1 + _windows_quoted_len(str(arg))
    return length


def _replacement_forms(value: str) -> list[str]:
    trimmed = value.rstrip("\\/")
    if not trimmed:
        return []
    forward = trimmed.replace("\\", "/")
    back = trimmed.replace("/", "\\")
    forms: list[str] = []
    for item in (trimmed, forward, back):
        if item and item not in forms:
            forms.append(item)
    return forms


def _replace_case_insensitive(haystack: str, needle: str, replacement: str) -> str:
    if not haystack or not needle:
        return haystack
    lowered = haystack.lower()
    needle_lower = needle.lower()
    # ASCII case folding keeps byte offsets stable; paths in this app are
    # ASCII/Cyrillic but only ASCII case differences can change length.
    if len(haystack) == len(haystack.encode("utf-8", errors="ignore")):
        index = 0
        output: list[str] = []
        while True:
            found = lowered.find(needle_lower, index)
            if found < 0:
                output.append(haystack[index:])
                break
            output.append(haystack[index:found])
            output.append(replacement)
            index = found + len(needle)
        return "".join(output)
    # Non-ASCII safety fallback: compare character-by-character ignoring case.
    out: list[str] = []
    i = 0
    n = len(haystack)
    m = len(needle)
    while i < n:
        if i + m <= n and haystack[i : i + m].lower() == needle_lower:
            out.append(replacement)
            i += m
        else:
            out.append(haystack[i])
            i += 1
    return "".join(out)


def compact_runtime_paths(argv: list[str], runtime_root: Path, cwd: Path) -> list[str]:
    """Rewrite absolute active-runtime paths to paths relative to ``bin``.

    Shipped presets repeat the full runtime path for every blob/lua/list
    reference; since the engine working directory is ``bin``, rewriting
    ``bin\\file`` to ``file`` and ``active_root\\lua\\x`` to ``..\\lua\\x``
    keeps long strategies below the Windows command-line limit without using
    the engine's 16 KiB ``@command.args`` file.
    """
    root_forms = _replacement_forms(str(runtime_root))
    cwd_forms = _replacement_forms(str(cwd))
    if not root_forms or not cwd_forms:
        return argv
    result: list[str] = []
    for value in argv:
        text = str(value)
        for prefix in cwd_forms:
            for separator in ("\\", "/"):
                text = _replace_case_insensitive(text, f"{prefix}{separator}", "")
        for prefix in root_forms:
            for separator, replacement in (("\\", "..\\"), ("/", "../")):
                text = _replace_case_insensitive(
                    text, f"{prefix}{separator}", replacement
                )
        result.append(text)
    return result


def build_launch_command(executable: str | Path, args_path: str | Path) -> list[str]:
    """``[exe, "@<absolute config path>"]`` — the only form the engine accepts.

    Never leaves a Windows ``\\\\?\\`` prefix on the path: winws2 fails to
    open such a path and logs ``could not load config file``.
    """
    resolved = _plain_absolute_path(Path(args_path))
    return [str(executable), "@" + str(resolved)]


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


def prepare_engine_launch(
    command: Sequence[str],
    root: Path,
) -> tuple[list[str], Path | None]:
    """Return the argv for Windows, using direct argv whenever it fits.

    Direct argv is preferred because it avoids file I/O and because the
    engine's config file limit (16380 bytes, one file only) is smaller than the
    Windows CreateProcess limit. A command that exceeds CreateProcess and
    cannot fit the config file is rejected before any process is started.
    """
    if not command:
        raise ValueError("engine command is empty")
    executable = str(command[0])
    argv = [str(arg) for arg in command[1:]]
    length = command_line_length(executable, argv)
    if length <= WINDOWS_COMMAND_LINE_LIMIT:
        return [executable, *argv], None
    formatted = format_args_file(argv)
    if len(formatted.encode("utf-8")) > ENGINE_CONFIG_MAX_BYTES:
        raise ValueError(
            f"strategy command line is too long to launch the engine: {length} characters "
            f"(Windows limit {WINDOWS_COMMAND_LINE_LIMIT}); the engine accepts a single "
            f"@config file of at most {ENGINE_CONFIG_MAX_BYTES} bytes, so this command "
            "cannot be passed safely"
        )
    launch, args_path = launch_via_file([executable, *argv], Path(root))
    validate_args_file(args_path)
    return launch, args_path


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
