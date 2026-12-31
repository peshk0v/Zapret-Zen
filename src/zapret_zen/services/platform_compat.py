"""Платформенные различия Windows/Linux для Python-слоя.

Модуль держит в одном месте всё, что зависит от ОС: пути XDG/FHS, имя
движка, повышение привилегий через ``pkexec``/polkit, управление процессами
и системный ``hosts``. Остальной код импортирует отсюда константы и
функции, а не проверяет ``sys.platform`` хаотично.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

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

#: macOS LaunchAgent label (reverse-DNS) and bundle identifier (stable base;
#: beta builds use the channel-aware helpers below).
MACOS_LAUNCH_AGENT_LABEL = "com.peshkov.zapret-zen"
MACOS_BUNDLE_ID = "com.peshkov.zapret-zen"


def _branding():
    from zapret_zen import branding

    return branding


def profile_dir_name(channel: str | None = None) -> str:
    """Per-channel profile directory name (stable keeps ``Zapret-Zen``)."""
    return _branding().profile_dir_name(channel)


def linux_profile_dir_name(channel: str | None = None) -> str:
    return _branding().linux_profile_dir_name(channel)


def macos_bundle_id(channel: str | None = None) -> str:
    return _branding().macos_bundle_id(channel)


def macos_launch_agent_label(channel: str | None = None) -> str:
    return _branding().macos_launch_agent_label(channel)


def linux_desktop_id(channel: str | None = None) -> str:
    return _branding().linux_desktop_id(channel)

#: The zapret2 capture engine exists on Windows (winws2/WinDivert), Linux
#: (nfqws2/NFQUEUE) and macOS (utunws2/utun+PF+BPF).
CAPTURE_ENGINE_AVAILABLE = IS_WINDOWS or IS_LINUX or IS_MACOS

# Имя движка в runtime-паке: Windows — winws2.exe, Linux — nfqws2,
# macOS — utunws2.
ENGINE_EXE = (
    "winws2.exe"
    if IS_WINDOWS
    else ("nfqws2" if IS_LINUX else ("utunws2" if IS_MACOS else ""))
)
LEGACY_ENGINE_EXE = (
    "winws.exe"
    if IS_WINDOWS
    else ("nfqws2" if IS_LINUX else ("utunws2" if IS_MACOS else ""))
)

RUNTIME_PACK = (
    "zapret-discord-youtube"
    if IS_WINDOWS
    else ("zapret2-linux" if IS_LINUX else "zapret2-macos")
)
SYSTEM_HOSTS_PATH = (
    Path(r"C:\Windows\System32\drivers\etc\hosts") if IS_WINDOWS else Path("/etc/hosts")
)


def _normalize_arch(value: str | None) -> str:
    text = str(value or "").strip().lower()
    if text in {"x86_64", "x86-64", "amd64", "x64", "em64t"}:
        return "x86_64"
    if text in {"arm64", "aarch64", "armv8", "armv8l", "arm64e"}:
        return "arm64"
    if text in {"i386", "i686", "x86", "ia32"}:
        return "x86"
    return text or "unknown"


def _default_sysctl_reader(name: str) -> str:
    if not IS_MACOS:
        return ""
    sysctl = shutil.which("sysctl") or "/usr/sbin/sysctl"
    try:
        proc = subprocess.run(
            [sysctl, "-n", name],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


@dataclass(frozen=True)
class PlatformInfo:
    """Operating-system and CPU architecture detected at runtime.

    On macOS the Python interpreter may run under Rosetta 2 (x86_64 process on
    Apple Silicon hardware). ``process_arch`` describes the interpreter while
    ``arch`` describes the actual OS/hardware environment; ``is_rosetta`` marks
    the translation layer so callers never confuse it with an Intel Mac.
    """

    os_name: str
    system: str
    identifier: str
    arch: str
    process_arch: str
    python_arch: str
    is_rosetta: bool
    version: str
    supported: bool


def detect_platform_info(
    *,
    sys_platform: str | None = None,
    machine: str | None = None,
    mac_version: str | None = None,
    sysctl_reader: Callable[[str], str] | None = None,
) -> PlatformInfo:
    """Detect the real OS environment (injectable for tests)."""
    platform_value = sys.platform if sys_platform is None else sys_platform
    if platform_value.startswith("win"):
        os_name = "windows"
        system = "Windows"
    elif platform_value.startswith("linux"):
        os_name = "linux"
        system = "Linux"
    elif platform_value == "darwin":
        os_name = "macos"
        system = "Darwin"
    else:
        os_name = "unknown"
        system = platform.system() or platform_value

    raw_machine = machine if machine is not None else platform.machine()
    process_arch = _normalize_arch(raw_machine)
    python_arch = process_arch
    arch = process_arch
    is_rosetta = False
    version = mac_version or ""
    if os_name == "macos":
        reader = sysctl_reader or _default_sysctl_reader
        translated = reader("sysctl.proc_translated") == "1"
        arm64_optional = reader("hw.optional.arm64") == "1"
        if arm64_optional or (translated and process_arch == "x86_64"):
            arch = "arm64"
        if translated:
            is_rosetta = True
        if not version:
            try:
                version = platform.mac_ver()[0] or ""
            except Exception:
                version = ""

    if os_name == "macos":
        supported_arch = arch in {"arm64", "x86_64"}
    elif os_name == "linux":
        supported_arch = arch in {"arm64", "x86_64"}
    elif os_name == "windows":
        supported_arch = arch in {"x86_64", "arm64"}
    else:
        supported_arch = False
    identifier = f"{os_name}-{arch}" if supported_arch else f"{os_name}-{arch}" if os_name != "unknown" else "unknown"
    return PlatformInfo(
        os_name=os_name,
        system=system,
        identifier=identifier,
        arch=arch,
        process_arch=process_arch,
        python_arch=python_arch,
        is_rosetta=is_rosetta,
        version=version,
        supported=supported_arch,
    )


@dataclass(frozen=True)
class PlatformCapabilities:
    """Honest capability matrix consumed by UI/diagnostics."""

    engine_available: bool
    engine: str
    runtime_pack: str
    capture: str
    dns_backend: str
    firewall_backend: str
    autostart_kind: str
    privilege_mechanism: str
    installer_kind: str


def platform_capabilities(info: PlatformInfo | None = None) -> PlatformCapabilities:
    info = info or platform_info()
    if IS_WINDOWS:
        return PlatformCapabilities(
            engine_available=True,
            engine="winws2.exe",
            runtime_pack="zapret-discord-youtube",
            capture="windivert",
            dns_backend="netsh",
            firewall_backend="netsh",
            autostart_kind="task_scheduler",
            privilege_mechanism="uac",
            installer_kind="inno",
        )
    if IS_LINUX:
        return PlatformCapabilities(
            engine_available=True,
            engine="nfqws2",
            runtime_pack="zapret2-linux",
            capture="netfilter",
            dns_backend="resolvectl",
            firewall_backend="nftables",
            autostart_kind="xdg_autostart",
            privilege_mechanism="polkit",
            installer_kind="linux_package",
        )
    if IS_MACOS:
        return PlatformCapabilities(
            engine_available=True,
            engine="utunws2",
            runtime_pack="zapret2-macos",
            capture="utun",
            dns_backend="networksetup",
            firewall_backend="pf",
            autostart_kind="launch_agent",
            privilege_mechanism="osascript_or_root",
            installer_kind="app_bundle",
        )
    return PlatformCapabilities(
        engine_available=False,
        engine="",
        runtime_pack="",
        capture="none",
        dns_backend="",
        firewall_backend="",
        autostart_kind="",
        privilege_mechanism="",
        installer_kind="",
    )


_PLATFORM_INFO_CACHE: PlatformInfo | None = None


def platform_info() -> PlatformInfo:
    global _PLATFORM_INFO_CACHE
    if _PLATFORM_INFO_CACHE is None:
        _PLATFORM_INFO_CACHE = detect_platform_info()
    return _PLATFORM_INFO_CACHE


def platform_identifier() -> str:
    return platform_info().identifier


def platform_arch() -> str:
    """Hardware/OS architecture (``arm64`` on Apple Silicon even under Rosetta)."""
    return platform_info().arch


def is_rosetta() -> bool:
    return platform_info().is_rosetta


def macos_hardware_model(
    *, sysctl_reader: Callable[[str], str] | None = None
) -> str:
    """Return the Mac hardware model identifier (``hw.model``) or ``""``.

    ``sysctl`` is a public system interface; reading ``hw.model`` is used to
    distinguish Touch Bar MacBook Pro models from other Intel Macs without
    probing private Touch Bar frameworks. The reader is injectable for tests.
    """
    if not IS_MACOS:
        return ""
    reader = sysctl_reader or _default_sysctl_reader
    try:
        return str(reader("hw.model") or "").strip()
    except Exception:
        return ""


PLATFORM_INFO: PlatformInfo = platform_info()
ARCH = PLATFORM_INFO.arch
PROCESS_ARCH = PLATFORM_INFO.process_arch
IS_ROSETTA = PLATFORM_INFO.is_rosetta
PLATFORM_IDENTIFIER = PLATFORM_INFO.identifier
PLATFORM_SUPPORTED = PLATFORM_INFO.supported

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
    # Installed lazily from a packaged/Homebrew bundle with a matching rule.
    Path("/opt/zapret-zen-package/libexec") / HELPER_NAME,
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


def _home_dir() -> Path:
    home = os.environ.get("HOME", "").strip()
    return Path(home).expanduser() if home else Path.home()


def macos_application_support_root() -> Path:
    return _home_dir() / "Library" / "Application Support" / profile_dir_name()


def macos_cache_root() -> Path:
    return _home_dir() / "Library" / "Caches" / profile_dir_name()


def macos_logs_root() -> Path:
    return _home_dir() / "Library" / "Logs" / profile_dir_name()


def macos_launch_agent_path() -> Path:
    return (
        _home_dir()
        / "Library"
        / "LaunchAgents"
        / f"{macos_launch_agent_label()}.plist"
    )


def user_data_root() -> Path:
    """Каталог состояния приложения (совпадает с ``zen-core::paths``).

    Stable/development: Windows ``%APPDATA%\\Zapret-Zen``, Linux
    ``~/.zapret-zen``, macOS ``~/Library/Application Support/Zapret-Zen``.
    Beta/unknown builds use the ``* Beta`` / ``.zapret-zen-beta`` variant so
    stable and beta profiles never collide. Stable keeps the historical path
    so existing installations and user data are preserved.
    """
    if IS_WINDOWS:
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / profile_dir_name()
    if IS_MACOS:
        return macos_application_support_root()
    return _home_dir() / linux_profile_dir_name()


def user_config_root() -> Path:
    """Каталог конфигов и тем: совпадает с профилем на всех ОС."""
    return user_data_root()


def user_cache_root() -> Path:
    """Корень кэша; на macOS — ``~/Library/Caches/Zapret-Zen``."""
    if IS_MACOS:
        return macos_cache_root()
    return user_data_root()


def user_logs_root() -> Path:
    """Корень логов; на macOS — ``~/Library/Logs/<profile>``."""
    if IS_MACOS:
        return macos_logs_root()
    return user_data_root() / "logs"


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
    if IS_MACOS:
        # macOS has no Linux capabilities; root is required for pf/route/DNS.
        return is_root()
    if is_root():
        return True
    return bool(_cap_effective() & (1 << 12))


def has_cap_net_raw() -> bool:
    if IS_WINDOWS:
        return True
    if IS_MACOS:
        return is_root()
    if is_root():
        return True
    return bool(_cap_effective() & (1 << 13))


def is_root() -> bool:
    return IS_WINDOWS or getattr(os, "geteuid", lambda: 0)() == 0


def is_privileged() -> bool:
    """Достаточно ли прав для nftables и nfqws2."""
    return is_root() or has_cap_net_admin()


# Installed location of the AppImage's own privileged helper (outside the
# read-only FUSE mount). /opt is a symlink to /var/opt on Fedora Atomic/Bazzite.
APPIMAGE_HELPER_PATH = Path("/opt/zapret-zen-appimage/libexec") / HELPER_NAME
APPIMAGE_MANIFEST_PATH = Path("/opt/zapret-zen-appimage/manifest.sha256")
APPIMAGE_POLICY_PATH = Path("/etc/polkit-1/actions/org.zapretzen.policy")
APPIMAGE_RULES_PATH = Path("/etc/polkit-1/rules.d/49-zapret-zen.rules")
PACKAGED_HELPER_DIR = Path("/opt/zapret-zen-package/libexec")
PACKAGED_HELPER_PATH = PACKAGED_HELPER_DIR / HELPER_NAME
PACKAGED_MANIFEST_PATH = Path("/opt/zapret-zen-package/manifest.sha256")
PACKAGED_POLICY_PATH = Path("/etc/polkit-1/actions/org.zapretzen.policy")
PACKAGED_RULES_PATH = Path("/etc/polkit-1/rules.d/49-zapret-zen.rules")
SYSTEM_HELPER_PATH = "/usr/libexec/zapret-zen/zapret-zen-privileged"

_last_helper_error = ""


def last_helper_error() -> str:
    """Human-readable reason of the last privileged-helper startup failure."""
    return _last_helper_error


def set_helper_error(message: str) -> None:
    global _last_helper_error
    _last_helper_error = str(message or "")


def _sha256_files(paths: list[Path]) -> str:
    hasher = hashlib.sha256()
    for path in paths:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                hasher.update(chunk)
    return hasher.hexdigest()


def is_appimage_runtime() -> bool:
    """True when the current process is a Zapret-Zen AppImage."""
    try:
        from zapret_zen.runtime_env import is_appimage

        return bool(is_appimage())
    except Exception:
        return False


def _appimage_bundled_helper_files() -> tuple[Path, Path, Path] | None:
    """Bundled helper, policy and rules inside the AppImage AppDir."""
    try:
        from zapret_zen.runtime_env import is_appimage, packaged_install_root
    except Exception:
        return None
    try:
        if not is_appimage():
            return None
        install_root = packaged_install_root()
        appdir_env = os.environ.get("APPDIR", "").strip()
        if appdir_env:
            appdir = Path(appdir_env)
        else:
            parents = install_root.parents
            if len(parents) < 3:
                return None
            appdir = parents[2]
        helper = install_root / "libexec" / HELPER_NAME
        policy = appdir / "usr" / "share" / "polkit-1" / "actions" / "org.zapretzen.policy"
        rules = appdir / "usr" / "share" / "polkit-1" / "rules.d" / "49-zapret-zen.rules"
        if helper.is_file() and policy.is_file() and rules.is_file():
            return helper, policy, rules
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def _packaged_bundled_helper_files() -> tuple[Path, Path, Path] | None:
    """Bundled helper, polkit policy and rules inside a packaged bundle."""
    try:
        from zapret_zen.runtime_env import (
            is_appimage,
            is_packaged_runtime,
            packaged_install_root,
        )

        if is_appimage() or not is_packaged_runtime():
            return None
        root = packaged_install_root()
        helper = root / "libexec" / HELPER_NAME
        policy = root / "org.zapretzen.policy"
        rules = root / "49-zapret-zen.rules"
        if helper.is_file() and policy.is_file() and rules.is_file():
            return helper, policy, rules
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def _replace_polkit_helper_path(text: str, helper_path: str) -> str:
    replaced = text.replace(SYSTEM_HELPER_PATH, helper_path)
    canonical_helper = (
        "/var/opt/" + helper_path[len("/opt/") :]
        if helper_path.startswith("/opt/")
        else helper_path
    )
    if canonical_helper != helper_path:
        replaced = replaced.replace(
            f'action.lookup("program") !== "{helper_path}"',
            f'(action.lookup("program") !== "{helper_path}" && '
            f'action.lookup("program") !== "{canonical_helper}")',
        )
    return replaced


def _packaged_helper_payload() -> tuple[bytes, bytes, bytes] | None:
    bundled = _packaged_bundled_helper_files()
    if bundled is None:
        return None
    helper, policy, rules = bundled
    try:
        helper_bytes = helper.read_bytes()
        policy_text = _replace_polkit_helper_path(
            policy.read_text(encoding="utf-8"), str(PACKAGED_HELPER_PATH)
        )
        rules_text = _replace_polkit_helper_path(
            rules.read_text(encoding="utf-8"), str(PACKAGED_HELPER_PATH)
        )
    except (OSError, UnicodeError):
        return None
    return helper_bytes, policy_text.encode("utf-8"), rules_text.encode("utf-8")


def _packaged_helper_hash() -> str | None:
    payload = _packaged_helper_payload()
    if payload is None:
        return None
    return hashlib.sha256(b"".join(payload)).hexdigest()


def packaged_helper_installed() -> bool:
    helper = PACKAGED_HELPER_PATH
    try:
        if not helper.is_file() or not os.access(helper, os.X_OK):
            return False
    except OSError:
        return False
    if not is_trusted_privileged_helper(helper):
        return False
    try:
        manifest_parts = PACKAGED_MANIFEST_PATH.read_text(
            encoding="utf-8", errors="replace"
        ).split()
    except OSError:
        return False
    if not manifest_parts:
        return False
    expected = _packaged_helper_hash()
    if expected is None:
        return True
    return manifest_parts[0].strip().lower() == expected.lower()


def install_packaged_helper() -> bool:
    """Install bundled helper/polkit files for Homebrew/tarball installs.

    Homebrew cannot install a root-owned helper or polkit rule itself: its
    Cellar helper is user-writable and pkexec must not elevate it. On the
    first interactive privileged action the bundled helper is installed to
    the root-owned /opt/zapret-zen-package tree (one pkexec prompt) together
    with a polkit rule that makes later launches and autostart passwordless
    for members of wheel/sudo.
    """
    if IS_WINDOWS or not IS_LINUX:
        return False
    if is_appimage_runtime():
        return False
    if packaged_helper_installed():
        set_helper_error("")
        return True
    payload = _packaged_helper_payload()
    if payload is None:
        return False
    helper_bytes, policy_bytes, rules_bytes = payload
    pkexec = shutil.which("pkexec")
    if pkexec is None and not is_privileged():
        set_helper_error(
            "pkexec не найден. Установите polkit (пакет polkit или policykit-1), "
            "чтобы выполнять привилегированные действия."
        )
        return False
    script = (
        "set -eu\n"
        "install -d -m 0755 /opt/zapret-zen-package/libexec\n"
        'install -m 0755 "$1" /opt/zapret-zen-package/libexec/zapret-zen-privileged\n'
        'install -D -m 0644 "$2" /etc/polkit-1/actions/org.zapretzen.policy\n'
        'install -D -m 0644 "$3" /etc/polkit-1/rules.d/49-zapret-zen.rules\n'
        'cat "$1" "$2" "$3" | sha256sum > /opt/zapret-zen-package/manifest.sha256\n'
        "chmod 0644 /opt/zapret-zen-package/manifest.sha256\n"
        "chown -R root:root /opt/zapret-zen-package\n"
        "if command -v restorecon >/dev/null 2>&1; then\n"
        "  restorecon -RF /opt/zapret-zen-package \\\n"
        "    /etc/polkit-1/actions/org.zapretzen.policy \\\n"
        "    /etc/polkit-1/rules.d/49-zapret-zen.rules >/dev/null 2>&1 || true\n"
        "fi\n"
    )
    try:
        with tempfile.TemporaryDirectory(prefix="zapret-zen-package-") as temp:
            stage = Path(temp)
            try:
                stage.chmod(0o755)
            except OSError:
                pass
            staged_helper = stage / HELPER_NAME
            staged_policy = stage / "org.zapretzen.policy"
            staged_rules = stage / "49-zapret-zen.rules"
            staged_helper.write_bytes(helper_bytes)
            staged_policy.write_bytes(policy_bytes)
            staged_rules.write_bytes(rules_bytes)
            staged_helper.chmod(0o755)
            staged_policy.chmod(0o644)
            staged_rules.chmod(0o644)
            prefix = [] if is_privileged() else [pkexec]
            command = [
                *prefix,
                "/bin/sh",
                "-c",
                script,
                "--",
                str(staged_helper),
                str(staged_policy),
                str(staged_rules),
            ]
            try:
                proc = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=300,
                )
            except subprocess.TimeoutExpired:
                set_helper_error(
                    "Установка привилегированного помощника Zapret-Zen прервана по "
                    "таймауту: аутентификация polkit не завершена."
                )
                return False
            except OSError as error:
                set_helper_error(f"Не удалось запустить pkexec: {error}")
                return False
    except OSError as error:
        set_helper_error(
            f"Не удалось подготовить файлы привилегированного помощника: {error}"
        )
        return False
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        if "setuid" in detail.lower():
            detail = f"pkexec установлен без setuid-бита ({detail})"
        if not detail:
            detail = f"pkexec завершился с кодом {proc.returncode}"
        set_helper_error(
            "Не удалось установить привилегированный помощник Zapret-Zen через "
            f"polkit: {detail}. Проверьте, что установлен polkit и доступен агент "
            "аутентификации."
        )
        return False
    if not packaged_helper_installed():
        set_helper_error(
            "После установки привилегированный помощник Zapret-Zen не найден по "
            "пути /opt/zapret-zen-package/libexec/zapret-zen-privileged."
        )
        return False
    set_helper_error("")
    return True


def appimage_helper_installed() -> bool:
    """True when the installed AppImage helper matches this image's payload."""
    if not APPIMAGE_HELPER_PATH.is_file() or not os.access(APPIMAGE_HELPER_PATH, os.X_OK):
        return False
    try:
        manifest_parts = APPIMAGE_MANIFEST_PATH.read_text(encoding="utf-8", errors="replace").split()
    except OSError:
        return False
    if not manifest_parts:
        return False
    bundled = _appimage_bundled_helper_files()
    if bundled is None:
        # Extracted/unknown AppDir: an executable helper with a manifest from
        # root is the best available contract.
        return True
    try:
        expected = _sha256_files(list(bundled))
    except OSError:
        return False
    return manifest_parts[0].strip().lower() == expected.lower()


def install_appimage_helper() -> bool:
    """Install the AppImage helper/polkit files through pkexec on demand.

    Called from a background/worker action only, never from AppRun or the
    startup path: the UI must open even when polkit authentication is denied,
    unavailable or merely slow. Failure is recorded in ``last_helper_error``
    and reported by the caller instead of terminating the application.
    """
    if IS_WINDOWS or not IS_LINUX:
        return False
    if not is_appimage_runtime():
        return False
    if appimage_helper_installed():
        set_helper_error("")
        return True
    bundled = _appimage_bundled_helper_files()
    if bundled is None:
        set_helper_error(
            "В образе AppImage не найден встроенный привилегированный помощник "
            "zapret-zen-privileged или файлы polkit."
        )
        return False
    bundled_helper, bundled_policy, bundled_rules = bundled
    pkexec = shutil.which("pkexec")
    if pkexec is None and not is_privileged():
        set_helper_error(
            "pkexec не найден. Установите polkit (пакет polkit или policykit-1), "
            "чтобы выполнять привилегированные действия."
        )
        return False
    script = (
        "set -eu\n"
        "install -d -m 0755 /opt/zapret-zen-appimage/libexec\n"
        'install -m 0755 "$1" /opt/zapret-zen-appimage/libexec/zapret-zen-privileged\n'
        'install -D -m 0644 "$2" /etc/polkit-1/actions/org.zapretzen.policy\n'
        'install -D -m 0644 "$3" /etc/polkit-1/rules.d/49-zapret-zen.rules\n'
        'cat "$1" "$2" "$3" | sha256sum > /opt/zapret-zen-appimage/manifest.sha256\n'
        "chmod 0644 /opt/zapret-zen-appimage/manifest.sha256\n"
        "chown -R root:root /opt/zapret-zen-appimage\n"
        "if command -v restorecon >/dev/null 2>&1; then\n"
        "  restorecon -RF /opt/zapret-zen-appimage \\\n"
        "    /etc/polkit-1/actions/org.zapretzen.policy \\\n"
        "    /etc/polkit-1/rules.d/49-zapret-zen.rules >/dev/null 2>&1 || true\n"
        "fi\n"
    )
    try:
        with tempfile.TemporaryDirectory(prefix="zapret-zen-appimage-") as temp:
            stage = Path(temp)
            try:
                stage.chmod(0o755)
            except OSError:
                pass
            staged_helper = stage / HELPER_NAME
            staged_policy = stage / "org.zapretzen.policy"
            staged_rules = stage / "49-zapret-zen.rules"
            shutil.copy2(bundled_helper, staged_helper)
            shutil.copy2(bundled_policy, staged_policy)
            shutil.copy2(bundled_rules, staged_rules)
            staged_helper.chmod(0o755)
            staged_policy.chmod(0o644)
            staged_rules.chmod(0o644)
            prefix = [] if is_privileged() else [pkexec]
            command = [
                *prefix,
                "/bin/sh",
                "-c",
                script,
                "--",
                str(staged_helper),
                str(staged_policy),
                str(staged_rules),
            ]
            try:
                proc = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=300,
                )
            except subprocess.TimeoutExpired:
                set_helper_error(
                    "Установка привилегированного помощника Zapret-Zen прервана по "
                    "таймауту: аутентификация polkit не завершена."
                )
                return False
            except OSError as error:
                set_helper_error(f"Не удалось запустить pkexec: {error}")
                return False
    except OSError as error:
        set_helper_error(
            f"Не удалось подготовить файлы привилегированного помощника: {error}"
        )
        return False
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        if "setuid" in detail.lower():
            detail = f"pkexec установлен без setuid-бита ({detail})"
        if not detail:
            detail = f"pkexec завершился с кодом {proc.returncode}"
        set_helper_error(
            "Не удалось установить привилегированный помощник Zapret-Zen через "
            f"polkit: {detail}. Проверьте, что установлен polkit и доступен агент "
            "аутентификации."
        )
        return False
    if not appimage_helper_installed():
        set_helper_error(
            "После установки привилегированный помощник Zapret-Zen не найден по "
            "пути /opt/zapret-zen-appimage/libexec/zapret-zen-privileged."
        )
        return False
    set_helper_error("")
    return True


def _dev_helper_candidates(repo_root: Path) -> list[Path]:
    """Пути к helper в дереве исходников для текущей архитектуры.

    Обычный ``cargo build`` кладёт бинарь в ``target/{release,debug}``;
    сборка с ``--target <triple>`` — в ``target/<triple>/{release,debug}``.
    """
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    target = repo_root / "core-rs" / "target"
    bases = [target / f"{arch}-unknown-linux-gnu", target] if arch else [target]
    candidates: list[Path] = []
    for base in bases:
        for profile in ("release", "debug"):
            candidates.append(base / profile / HELPER_NAME)
    return candidates


def is_trusted_privileged_helper(path: Path) -> bool:
    """Whether ``path`` is safe to execute as root through ``pkexec``.

    A helper run with administrator privileges must live in a root-owned
    directory tree and must not be writable by group/other users. This rejects
    user-writable installations (Homebrew/Linuxbrew Cellar, extracted archives
    under a home directory, ``/tmp``) that pkexec would otherwise launch as the
    superuser after asking for a password.
    """
    if IS_WINDOWS:
        return True
    try:
        resolved = path.resolve(strict=True)
        info = resolved.stat()
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    # Homebrew/Linuxbrew kegs are user-managed and are never covered by the
    # system polkit action/rule installed for /usr/libexec/zapret-zen; never
    # ask pkexec to elevate a helper from a Cellar (even if root-owned).
    if "Cellar" in resolved.parts:
        return False
    if info.st_uid != 0 or (info.st_mode & 0o022) != 0:
        return False
    parent = resolved.parent
    while True:
        try:
            parent_info = parent.stat()
        except OSError:
            return False
        if not stat.S_ISDIR(parent_info.st_mode):
            return False
        if parent_info.st_uid != 0 or (parent_info.st_mode & 0o022) != 0:
            return False
        if parent == Path("/") or parent == parent.parent:
            break
        parent = parent.parent
    return True


def find_privileged_helper() -> Path | None:
    if IS_MACOS:
        # There is no persistent helper on macOS (Step 2 blocker); never look
        # for Linux polkit helpers or pkexec binaries here.
        return None
    override = os.environ.get(HELPER_ENV, "").strip()
    if override:
        candidate = Path(override)
        if candidate.is_file():
            if is_trusted_privileged_helper(candidate):
                return candidate
            set_helper_error(
                "Привилегированный помощник из пользовательского каталога "
                f"отклонён: {candidate}. Установите системный пакет "
                "zapret-zen или системный помощник /usr/libexec/zapret-zen/"
                "zapret-zen-privileged."
            )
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
                if candidate.is_file() and is_trusted_privileged_helper(candidate):
                    return candidate
    except Exception:
        pass
    for candidate in HELPER_INSTALL_PATHS:
        if candidate.is_file() and is_trusted_privileged_helper(candidate):
            return candidate
    # Запуск из исходников: Rust-helper лежит в core-rs/target/{release,debug}
    # или в core-rs/target/<triple>/{release,debug} при сборке с --target.
    try:
        root = Path(__file__).resolve().parents[3]
        for dev_helper in _dev_helper_candidates(root):
            if dev_helper.is_file():
                return dev_helper
    except (IndexError, OSError):
        pass
    found = shutil.which(HELPER_NAME)
    if found:
        candidate = Path(found)
        if is_trusted_privileged_helper(candidate):
            return candidate
    return None


def user_in_admin_group() -> bool:
    """Whether the current user can use the passwordless polkit rule."""
    if IS_WINDOWS:
        return True
    try:
        import grp
        import pwd

        entry = pwd.getpwuid(os.geteuid())
        gids = set(os.getgroups())
        gids.add(os.getegid())
        gids.add(entry.pw_gid)
        group_names = ("admin", "wheel") if IS_MACOS else ("wheel", "sudo")
        for name in group_names:
            try:
                group = grp.getgrnam(name)
            except KeyError:
                continue
            if group.gr_gid in gids or entry.pw_name in group.gr_mem:
                return True
    except Exception:
        return False
    return False


def _helper_path_variants(helper: Path) -> list[str]:
    variants = [str(helper)]
    try:
        resolved = str(helper.resolve(strict=False))
        if resolved not in variants:
            variants.append(resolved)
    except OSError:
        pass
    for value in list(variants):
        if value.startswith("/opt/"):
            canonical = "/var/opt/" + value[len("/opt/") :]
            if canonical not in variants:
                variants.append(canonical)
    return variants


def polkit_rule_allows_passwordless(helper: Path) -> bool:
    """True when an installed polkit rule grants passwordless helper start."""
    if not user_in_admin_group():
        return False
    variants = _helper_path_variants(helper)
    for directory in (
        Path("/etc/polkit-1/rules.d"),
        Path("/usr/share/polkit-1/rules.d"),
    ):
        try:
            entries = list(directory.glob("*.rules"))
        except OSError:
            continue
        for rule_file in entries:
            try:
                text = rule_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "polkit.Result.YES" not in text:
                continue
            if any(variant in text for variant in variants):
                return True
    return False


def helper_allows_passwordless_start(helper: Path | None = None) -> bool:
    """Whether starting the privileged helper needs no authentication prompt."""
    if IS_WINDOWS:
        return True
    if is_privileged():
        return True
    candidate = helper if helper is not None else find_privileged_helper()
    if candidate is None or not is_trusted_privileged_helper(candidate):
        return False
    return polkit_rule_allows_passwordless(candidate)


def elevation_prefix() -> list[str] | None:
    """Команда-префикс для запуска привилегированного helper через polkit."""
    if IS_WINDOWS or is_privileged():
        return []
    if IS_MACOS:
        return None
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
    if IS_MACOS:
        set_helper_error(
            "На macOS нет постоянного привилегированного помощника; "
            "запуск движка захвата не поддерживается."
        )
        return None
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
    return xdg_config_home() / "autostart" / f"{linux_desktop_id()}.desktop"


def autostart_launch_agent_path() -> Path:
    return macos_launch_agent_path()


def desktop_exec_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def autostart_error_hint(enabled: bool = True) -> tuple[str, str]:
    """``(ru, en)`` reason shown when an autostart change fails."""
    if IS_WINDOWS:
        if enabled:
            return (
                "Не удалось включить автозапуск. Проверьте права и политики безопасности Windows.",
                "Could not enable autostart. Check Windows permissions or security policies.",
            )
        return (
            "Не удалось отключить автозапуск. Проверьте права и политики безопасности Windows.",
            "Could not disable autostart. Check Windows permissions or security policies.",
        )
    if IS_MACOS:
        if enabled:
            return (
                "Не удалось включить автозапуск. Проверьте права на запись в "
                "~/Library/LaunchAgents и загрузку LaunchAgent.",
                "Could not enable autostart. Check write access to ~/Library/LaunchAgents "
                "and LaunchAgent loading.",
            )
        return (
            "Не удалось отключить автозапуск. Проверьте, что LaunchAgent Zapret-Zen "
            "удалён и выгружен.",
            "Could not disable autostart. Check that the Zapret-Zen LaunchAgent is "
            "removed and unloaded.",
        )
    if enabled:
        return (
            "Не удалось включить автозапуск. Проверьте права на запись в ~/.config/autostart.",
            "Could not enable autostart. Check write access to ~/.config/autostart.",
        )
    return (
        "Не удалось отключить автозапуск. Проверьте права на запись в ~/.config/autostart.",
        "Could not disable autostart. Check write access to ~/.config/autostart.",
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
    if IS_MACOS:
        if is_root():
            return Path("/Library/Caches") / profile_dir_name()
        return user_cache_root()
    if not IS_WINDOWS and is_root():
        return SYSTEM_CACHE_ROOT
    return user_cache_root()


def write_system_hosts(text: str) -> tuple[bool, str]:
    """Записать ``/etc/hosts`` напрямую, через polkit-helper или osascript.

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
    if IS_MACOS:
        try:
            from zapret_zen.services import macos_privileged

            result = macos_privileged.write_hosts_privileged(path, text)
            if result.ok:
                return True, ""
            return False, result.message
        except Exception as error:  # noqa: BLE001 - report, never hide
            return False, f"Не удалось записать hosts на macOS: {error}"
    try:
        from zapret_zen.services import privileged_daemon

        if privileged_daemon.ensure_started() and privileged_daemon.write_hosts(text):
            return True, ""
    except Exception:
        pass
    helper = find_privileged_helper()
    pkexec = shutil.which("pkexec")
    if helper is None or pkexec is None:
        return False, last_helper_error() or "Для записи /etc/hosts нужен polkit-helper zapret-zen-privileged."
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

