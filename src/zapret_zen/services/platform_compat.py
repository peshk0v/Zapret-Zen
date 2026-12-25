"""Платформенные различия Windows/Linux для Python-слоя.

Модуль держит в одном месте всё, что зависит от ОС: пути XDG/FHS, имя
движка, повышение привилегий через ``pkexec``/polkit, управление процессами
и системный ``hosts``. Остальной код импортирует отсюда константы и
функции, а не проверяет ``sys.platform`` хаотично.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")
IS_MACOS = sys.platform == "darwin"
# POSIX-движок (nfqws2) не поддерживает WinDivert-профили, поэтому платформенные
# проверки не должны считать их применёнными (см. youtube_ws_effective).
IS_POSIX = not IS_WINDOWS

APP_DIR_NAME = "Zapret-Zen"
# Linux-профиль: один скрытый каталог в home, как %APPDATA%\Zapret-Zen на
# Windows. Все изменяемые данные (settings, logs, cache, runtime, configs)
# лежат здесь, чтобы установка в /usr оставалась только для чтения.
LINUX_APP_DIR_NAME = ".zapret-zen"

# Имя движка в runtime-паке: Windows — winws2.exe, Linux — nfqws2.
ENGINE_EXE = "winws2.exe" if IS_WINDOWS else "nfqws2"
LEGACY_ENGINE_EXE = "winws.exe" if IS_WINDOWS else "nfqws2"

RUNTIME_PACK = "zapret-discord-youtube" if IS_WINDOWS else "zapret2-linux"
SYSTEM_HOSTS_PATH = (
    Path(r"C:\Windows\System32\drivers\etc\hosts") if IS_WINDOWS else Path("/etc/hosts")
)

# Системный кэш доступен root и обязан иметь o+x на каждом уровне, иначе
# nfqws2 после сброса CAP_DAC_OVERRIDE не сможет прочитать хостлисты.
SYSTEM_CACHE_ROOT = Path("/var/cache/zapret-zen")

POLKIT_ACTION = "org.zapretzen.run"
HELPER_NAME = "zapret-zen-privileged"
HELPER_ENV = "ZAPRET_ZEN_HELPER"
HELPER_INSTALL_PATHS = (
    Path("/usr/libexec/zapret-zen") / HELPER_NAME,
    Path("/usr/lib/zapret-zen") / HELPER_NAME,
    # Installed by the AppImage's one-time polkit integration (outside FUSE).
    Path("/opt/zapret-zen-appimage/libexec") / HELPER_NAME,
)


def _xdg_dir(env_name: str, home_suffix: str) -> Path:
    value = os.environ.get(env_name, "").strip()
    if value:
        return Path(value).expanduser()
    return Path.home() / home_suffix


def xdg_data_home() -> Path:
    return _xdg_dir("XDG_DATA_HOME", ".local/share")


def xdg_config_home() -> Path:
    return _xdg_dir("XDG_CONFIG_HOME", ".config")


def xdg_cache_home() -> Path:
    return _xdg_dir("XDG_CACHE_HOME", ".cache")


def user_data_root() -> Path:
    """Каталог состояния приложения (совпадает с ``zen-core::paths``).

    Windows: ``%APPDATA%\\Zapret-Zen``. Linux: ``~/.zapret-zen`` — один
    профиль на пользователя независимо от способа установки.
    """
    if IS_WINDOWS:
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / APP_DIR_NAME
    return Path.home() / LINUX_APP_DIR_NAME


def user_config_root() -> Path:
    """Каталог конфигов и тем: на обеих ОС совпадает с профилем."""
    return user_data_root()


def user_cache_root() -> Path:
    """Корень кэша; подкаталог ``cache/`` создаёт bootstrap."""
    return user_data_root()


def legacy_linux_data_root() -> Path:
    """Профиль Linux-сборок до перехода на ``~/.zapret-zen``."""
    return xdg_data_home() / APP_DIR_NAME


def legacy_linux_config_root() -> Path:
    """Каталог конфигов Linux-сборок до перехода на ``~/.zapret-zen``."""
    return xdg_config_home() / APP_DIR_NAME


def system_hosts_path() -> Path:
    return SYSTEM_HOSTS_PATH


def engine_runtime_dir(runtime_dir: Path) -> Path:
    return runtime_dir / RUNTIME_PACK


def popen_platform_kwargs() -> dict[str, object]:
    """Аргументы ``Popen`` для скрытого фонового процесса."""
    if IS_WINDOWS:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        return {"creationflags": flags, "startupinfo": startup}
    # Своя группа процессов: killpg гасит nfqws2 вместе с потомками.
    return {"start_new_session": True}


def _cap_effective() -> int:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("CapEff:"):
                return int(line.split(":", 1)[1].strip(), 16)
    except Exception:
        return 0
    return 0


def has_cap_net_admin() -> bool:
    if IS_WINDOWS:
        return True
    if is_root():
        return True
    return bool(_cap_effective() & (1 << 12))


def has_cap_net_raw() -> bool:
    if IS_WINDOWS:
        return True
    if is_root():
        return True
    return bool(_cap_effective() & (1 << 13))


def is_root() -> bool:
    return IS_WINDOWS or getattr(os, "geteuid", lambda: 0)() == 0


def is_privileged() -> bool:
    """Достаточно ли прав для nftables и nfqws2."""
    return is_root() or has_cap_net_admin()


def find_privileged_helper() -> Path | None:
    override = os.environ.get(HELPER_ENV, "").strip()
    if override:
        candidate = Path(override)
        if candidate.is_file():
            return candidate
    try:
        from zapret_zen.runtime_env import is_appimage, is_packaged_runtime, packaged_install_root

        # An AppImage's own bundle lives on a read-only FUSE mount; pkexec
        # cannot execute the helper from there. Only an installed helper
        # (HELPER_INSTALL_PATHS, including /opt/zapret-zen-appimage) is valid.
        if is_packaged_runtime() and not is_appimage():
            root = packaged_install_root()
            for candidate in (
                root / "libexec" / HELPER_NAME,
                root / HELPER_NAME,
            ):
                if candidate.is_file():
                    return candidate
    except Exception:
        pass
    for candidate in HELPER_INSTALL_PATHS:
        if candidate.is_file():
            return candidate
    # Запуск из исходников: Rust-helper лежит в core-rs/target/{release,debug}.
    try:
        root = Path(__file__).resolve().parents[3]
        for profile in ("release", "debug"):
            dev_helper = root / "core-rs" / "target" / profile / HELPER_NAME
            if dev_helper.is_file():
                return dev_helper
    except (IndexError, OSError):
        pass
    found = shutil.which(HELPER_NAME)
    return Path(found) if found else None


def elevation_prefix() -> list[str] | None:
    """Команда-префикс для запуска привилегированного helper через polkit."""
    if IS_WINDOWS or is_privileged():
        return []
    helper = find_privileged_helper()
    if helper is None:
        pkexec = shutil.which("pkexec")
        return [pkexec] if pkexec else None
    pkexec = shutil.which("pkexec") or "pkexec"
    return [pkexec, str(helper)]


def wrap_privileged(
    command: list[str],
    *,
    log_path: Path | None = None,
    capture_tcp: str = "",
    capture_udp: str = "",
) -> list[str] | None:
    """Обернуть argv движка в helper+pkexec; ``None`` — прав нет и helper не найден."""
    if IS_WINDOWS:
        return list(command)
    helper = find_privileged_helper()
    if helper is None:
        # Без helper нет ни nftables-правил, ни безопасного запуска.
        return None
    if is_privileged():
        # GUI запущен от root: helper всё равно нужен для nftables.
        args = [str(helper), "run"]
    else:
        pkexec = shutil.which("pkexec")
        if pkexec is None:
            return None
        args = [pkexec, str(helper), "run"]
    if log_path is not None:
        args += ["--log", str(log_path)]
    if capture_tcp:
        args += ["--capture-tcp", capture_tcp]
    if capture_udp:
        args += ["--capture-udp", capture_udp]
    args += ["--", *command]
    return args


def is_image_running(image_name: str) -> bool:
    """Есть ли процесс с таким именем (tasklist на Windows, /proc на Linux)."""
    name = image_name[:-4] if image_name.lower().endswith(".exe") else image_name
    if IS_WINDOWS:
        return False  # вызывает ProcessManager через tasklist
    proc = subprocess.run(
        ["pgrep", "-x", name],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0


def kill_image(image_name: str, *, timeout: float = 2.0) -> None:
    name = image_name[:-4] if image_name.lower().endswith(".exe") else image_name
    if IS_WINDOWS:
        return
    subprocess.run(["pkill", "-TERM", "-x", name], capture_output=True, check=False)
    if timeout > 0:
        import time

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not is_image_running(name):
                return
            time.sleep(0.1)
    subprocess.run(["pkill", "-KILL", "-x", name], capture_output=True, check=False)


def terminate_process_group(process: subprocess.Popen, *, grace: float = 3.0) -> None:
    """Мягко завершить процесс и его группу, затем добить."""
    if process.poll() is not None:
        return
    if IS_WINDOWS:
        process.terminate()
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            process.kill()
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            process.terminate()
        except OSError:
            pass
    try:
        process.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            process.kill()
        except OSError:
            pass


def autostart_desktop_path() -> Path:
    return xdg_config_home() / "autostart" / "zapret-zen.desktop"


def desktop_exec_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def autostart_error_hint() -> tuple[str, str]:
    """``(ru, en)`` reason shown when the autostart entry cannot be written."""
    if IS_WINDOWS:
        return (
            "Не удалось включить автозапуск. Проверьте права и политики безопасности Windows.",
            "Could not enable autostart. Check Windows permissions or security policies.",
        )
    return (
        "Не удалось включить автозапуск. Проверьте права на запись в ~/.config/autostart.",
        "Could not enable autostart. Check write access to ~/.config/autostart.",
    )


def mod_file_filter() -> tuple[str, str]:
    """``(ru, en)`` file-dialog filter for modification bundles."""
    return (
        "Совместимые файлы (*.txt *.conf *.bat *.lua);;Все файлы (*.*)",
        "Compatible files (*.txt *.conf *.bat *.lua);;All files (*.*)",
    )


def telegram_desktop_download_url() -> str:
    """Platform download page for Telegram Desktop (never a foreign binary)."""
    if IS_WINDOWS:
        return "https://desktop.telegram.org/"
    if IS_MACOS:
        return "https://macos.telegram.org/"
    return "https://telegram.org/dl/desktop/linux"


def system_cache_layout() -> Path:
    """Системный кэш, если он доступен на запись, иначе пользовательский."""
    if not IS_WINDOWS and is_root():
        return SYSTEM_CACHE_ROOT
    return user_cache_root()


def write_system_hosts(text: str) -> tuple[bool, str]:
    """Записать ``/etc/hosts`` напрямую или через polkit-helper.

    Возвращает ``(успех, сообщение_об_ошибке)``.
    """
    path = system_hosts_path()
    try:
        path.write_text(text, encoding="utf-8")
        return True, ""
    except PermissionError:
        if IS_WINDOWS:
            return False, "Недостаточно прав для записи системного файла hosts."
    except OSError as error:
        return False, f"Ошибка записи hosts: {error}"
    try:
        from zapret_zen.services import privileged_daemon

        if privileged_daemon.ensure_started() and privileged_daemon.write_hosts(text):
            return True, ""
    except Exception:
        pass
    helper = find_privileged_helper()
    pkexec = shutil.which("pkexec")
    if helper is None or pkexec is None:
        return False, "Для записи /etc/hosts нужен polkit-helper zapret-zen-privileged."
    import tempfile

    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as stream:
        stream.write(text)
        source = Path(stream.name)
    try:
        proc = subprocess.run(
            [pkexec, str(helper), "write-hosts", "--source", str(source)],
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        source.unlink(missing_ok=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        return False, detail or "polkit отклонил запись /etc/hosts."
    return True, ""

