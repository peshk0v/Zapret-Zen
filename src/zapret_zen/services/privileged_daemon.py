"""Клиент единственного привилегированного воркера Zapret-Zen.

Воркер — ``zapret-zen-privileged serve-privileged``, запущенный один раз через
``pkexec``. Он держит Unix-сокет с правами ``0600`` и владельцем текущего
пользователя. GUI общается с ним по построчному JSON, поэтому запуск,
остановка и перебор стратегий не вызывают новых окон polkit.

Сокет: ``/run/user/<uid>/zapret-zen-priv.sock`` (fallback
``/tmp/zapret-zen-<uid>.sock``).
"""

from __future__ import annotations

import json
import os
import socket
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from zapret_zen.services import platform_compat as platform

SOCKET_NAME = "zapret-zen-priv.sock"
LOCK_SUFFIX = ".lock"
_START_TIMEOUT = 90.0
_CALL_TIMEOUT = 90.0
# The worker outlives the GUI so the next launch reuses the socket and does
# not ask polkit for a password again. It retires after this idle period when
# the engine is not running, and at logout when its socket disappears.
_IDLE_TIMEOUT_ENV = "ZAPRET_ZEN_PRIV_IDLE_TIMEOUT"
_DEFAULT_IDLE_TIMEOUT = 7200
# A live but busy worker (a long "start" call blocks its accept loop) must not
# be replaced by a second worker with a fresh polkit prompt.
_BUSY_WAIT_TIMEOUT = _START_TIMEOUT
_START_ENV_KEYS = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "XDG_SESSION_TYPE",
    "DBUS_SESSION_BUS_ADDRESS",
    "QT_QPA_PLATFORM",
    "HOME",
    "USER",
    "LOGNAME",
    "PATH",
    "LANG",
    "LC_ALL",
)


class DaemonUnavailable(RuntimeError):
    """Воркер не запущен и поднять его не удалось."""


def socket_path(uid: int | None = None) -> Path:
    uid = os.getuid() if uid is None else uid
    runtime_dir = Path(f"/run/user/{uid}")
    if runtime_dir.is_dir():
        return runtime_dir / SOCKET_NAME
    return Path(f"/tmp/zapret-zen-{uid}.sock")


def _log_path(uid: int) -> Path:
    runtime_dir = Path(f"/run/user/{uid}")
    if runtime_dir.is_dir():
        return runtime_dir / "zapret-zen-priv.log"
    return Path(f"/tmp/zapret-zen-{uid}.log")


def _socket_is_ours(path: Path, uid: int) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if not stat.S_ISSOCK(info.st_mode):
        return False
    return info.st_uid == uid and (info.st_mode & 0o077) == 0


def _connect(path: Path, timeout: float = 1.0) -> socket.socket | None:
    if not _socket_is_ours(path, os.getuid()):
        return None
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
    except OSError:
        sock.close()
        return None
    return sock


def _call(payload: dict[str, Any], timeout: float = _CALL_TIMEOUT) -> dict[str, Any]:
    path = socket_path()
    sock = _connect(path, timeout=timeout)
    if sock is None:
        raise DaemonUnavailable("привилегированный воркер не запущен")
    try:
        with sock:
            stream = sock.makefile("rwb")
            stream.write(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
            stream.flush()
            line = stream.readline(4 * 1024 * 1024)
    except OSError as error:
        raise DaemonUnavailable(f"ошибка обмена с воркером: {error}") from error
    if not line:
        raise DaemonUnavailable("воркер закрыл соединение")
    try:
        reply = json.loads(line.decode("utf-8", errors="replace"))
    except ValueError as error:
        raise DaemonUnavailable(f"некорректный ответ воркера: {error}") from error
    if not isinstance(reply, dict):
        raise DaemonUnavailable("некорректный ответ воркера")
    if not reply.get("ok", False):
        raise DaemonUnavailable(str(reply.get("error") or "воркер отклонил команду"))
    return reply


def ping() -> bool:
    try:
        _call({"action": "ping"}, timeout=2.0)
        return True
    except Exception:
        return False


def _idle_timeout() -> int:
    try:
        value = int(os.environ.get(_IDLE_TIMEOUT_ENV, "").strip())
    except ValueError:
        return _DEFAULT_IDLE_TIMEOUT
    return max(0, value)


def _launch_command(helper: Path, uid: int, parent_pid: int) -> list[str]:
    command = [
        str(helper),
        "serve-privileged",
        "--socket",
        str(socket_path(uid)),
        "--uid",
        str(uid),
        "--parent-pid",
        str(parent_pid),
        "--idle-timeout",
        str(_idle_timeout()),
    ]
    if platform.is_privileged():
        return command
    pkexec = shutil.which("pkexec")
    if pkexec is None:
        raise DaemonUnavailable("pkexec не найден")
    return [pkexec, *command]


def ensure_started(*, force: bool = False, allow_prompt: bool = True) -> bool:
    """Поднять воркер один раз; повторные вызовы не показывают пароль.

    ``allow_prompt=False`` is used for login autostart: it only reuses an
    already running worker or a helper that polkit can launch without asking
    for a password. A missing helper is installed lazily on the first manual
    privileged action instead of prompting during boot.
    """
    if not platform.IS_LINUX:
        return False
    if not force and ping():
        return True
    helper = platform.find_privileged_helper()
    if helper is None and allow_prompt:
        if platform.is_appimage_runtime() and platform.install_appimage_helper():
            helper = platform.find_privileged_helper()
        elif platform.install_packaged_helper():
            helper = platform.find_privileged_helper()
    if helper is None:
        if not platform.last_helper_error():
            platform.set_helper_error(
                "Привилегированный помощник zapret-zen-privileged не найден. "
                "Установите Zapret-Zen пакетом (.deb/.rpm/AUR) или перезапустите "
                "AppImage, чтобы он установил помощник через polkit."
            )
        return False
    if not allow_prompt and not platform.helper_allows_passwordless_start(helper):
        platform.set_helper_error(
            "Автозапуск отложен: для запуска привилегированного помощника "
            "требуется аутентификация. Запустите Zapret-Zen вручную."
        )
        return False
    uid = os.getuid()
    path = socket_path(uid)
    lock_path = path.with_name(path.name + LOCK_SUFFIX)
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        lock_fd = -1

    import fcntl

    try:
        if lock_fd >= 0:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
        if ping():
            return True
        live = _connect(path, timeout=0.5)
        if live is not None:
            live.close()
            # A worker is listening but did not answer in time (busy with a
            # long request). Wait for it instead of spawning a second polkit
            # prompt and unlinking a healthy socket.
            deadline = time.monotonic() + _BUSY_WAIT_TIMEOUT
            while time.monotonic() < deadline:
                if ping():
                    return True
                time.sleep(0.25)
            return False
        if path.exists() or path.is_symlink():
            try:
                path.unlink()
            except OSError:
                pass
        # The worker outlives this GUI, but it stops the engine once this
        # process disappears (clean exit or crash).
        command = _launch_command(helper, uid, os.getpid())
        env = {key: os.environ[key] for key in _START_ENV_KEYS if key in os.environ}
        env.setdefault("PATH", os.environ.get("PATH", "/usr/bin:/bin"))
        try:
            # A new process group detaches the worker from the GUI's group
            # (signals sent to the GUI do not hit it) while keeping it in the
            # user's logind session: polkit maps pkexec to that session and
            # honours the cached "keep" authorization. ``setsid`` here would
            # make polkit treat the request as inactive and prompt every time.
            popen_extra: dict[str, object] = {}
            if hasattr(os, "setsid"):
                popen_extra["process_group"] = 0
            else:  # pragma: no cover - Python < 3.11
                popen_extra["start_new_session"] = True
            process = subprocess.Popen(
                command,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                **popen_extra,
            )
        except OSError:
            return False
        threading.Thread(
            target=process.wait,
            name="zapret-zen-privileged-reaper",
            daemon=True,
        ).start()
        deadline = time.monotonic() + _START_TIMEOUT
        while time.monotonic() < deadline:
            if ping():
                return True
            if process.poll() is not None:
                return False
            time.sleep(0.25)
        return False
    finally:
        if lock_fd >= 0:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)
            except OSError:
                pass


def start_engine(
    argv: list[str],
    *,
    capture_tcp: str = "",
    capture_udp: str = "",
    cwd: str | Path | None = None,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    if not ensure_started():
        detail = platform.last_helper_error() or "привилегированный воркер не запущен"
        raise DaemonUnavailable(detail)
    return _call(
        {
            "action": "start",
            "argv": [str(item) for item in argv],
            "capture_tcp": capture_tcp,
            "capture_udp": capture_udp,
            "cwd": str(cwd) if cwd is not None else "",
            "log": str(log_path) if log_path is not None else "",
        },
        timeout=_CALL_TIMEOUT,
    )


def stop_engine() -> bool:
    if not ping():
        return False
    try:
        _call({"action": "stop"})
        return True
    except DaemonUnavailable:
        return False


def engine_status() -> dict[str, Any] | None:
    try:
        return _call({"action": "status"}, timeout=2.0)
    except DaemonUnavailable:
        return None


def write_hosts(text: str) -> bool:
    if not ping():
        return False
    try:
        _call({"action": "write-hosts", "text": text})
        return True
    except DaemonUnavailable:
        return False


def set_quic_blocked(blocked: bool) -> bool:
    if not ping():
        return False
    try:
        _call({"action": "quic", "blocked": bool(blocked)})
        return True
    except DaemonUnavailable:
        return False


def shutdown() -> None:
    if not ping():
        return
    try:
        _call({"action": "shutdown"}, timeout=5.0)
    except DaemonUnavailable:
        pass
