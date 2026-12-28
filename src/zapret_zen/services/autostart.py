from __future__ import annotations

from pathlib import Path
import os
import shlex
import shutil
from subprocess import CompletedProcess
import subprocess
import sys

from zapret_zen.runtime_env import is_appimage
from zapret_zen.services import platform_compat as platform
from zapret_zen.services.logging_service import LoggingManager

if platform.IS_WINDOWS:
    import winreg


# One user-facing "Autostart" checkbox controls the complete startup
# behaviour: the OS login entry (``autostart_windows``), hiding the window to
# the tray on an autostart launch (``start_in_tray``) and starting the enabled
# application components with the autostart launch (``auto_run_components``).
# The individual keys stay in settings.json so existing profiles keep working.
AUTOSTART_SETTING_KEYS: tuple[str, ...] = (
    "autostart_windows",
    "start_in_tray",
    "auto_run_components",
)


def combined_autostart_enabled(settings: object, *, os_enabled: bool | None = None) -> bool:
    """Return whether the combined Autostart switch is enabled.

    ``autostart_windows`` is the stored OS login-entry flag (the historical
    name is kept for configuration compatibility).  The tray/component flags
    are part of the combined startup behaviour and are written together when
    the single checkbox changes, while legacy profiles that only set some of
    them are not silently rewritten on unrelated settings saves.
    """
    enabled = bool(getattr(settings, "autostart_windows", False))
    if os_enabled is not None:
        return enabled and bool(os_enabled)
    return enabled


def autostart_settings_payload(enabled: bool) -> dict[str, bool]:
    """Settings keys written when the single Autostart checkbox changes."""
    state = bool(enabled)
    return {key: state for key in AUTOSTART_SETTING_KEYS}


def _is_python_executable(path: Path) -> bool:
    name = path.name.lower()
    return name.startswith("python") or name in {"py", "pypy", "pypy3"}


class AutostartManager:
    """Автозапуск приложения при входе в систему.

    Windows: планировщик задач с повышением прав, затем ключ ``Run``.
    Linux: XDG-файл ``~/.config/autostart/zapret-zen.desktop``. Сам GUI
    запускается от пользователя; привилегии на nfqws2 выдаёт polkit.
    """

    RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
    APP_NAME = "ZapretZen"
    TASK_NAME = "ZapretZen"
    LEGACY_APP_NAMES = ("ZapretHub", "Zapret-Zen")

    def __init__(self, logging: LoggingManager) -> None:
        self.logging = logging

    # -- публичный API ----------------------------------------------------

    def is_enabled(self) -> bool:
        if platform.IS_WINDOWS:
            return self._task_exists() or self._run_entry_exists()
        return self._linux_entry_is_valid()

    def set_enabled(self, enabled: bool) -> bool:
        if platform.IS_WINDOWS:
            return self._set_enabled_windows(enabled)
        return self._set_enabled_linux(enabled)

    def ensure_runs_elevated(self) -> None:
        """Windows: перенести автозапуск в задачу с высокими правами.

        На Linux GUI намеренно не запускается от root, поэтому миграция не
        нужна: движок поднимается через pkexec по требованию.
        """
        if not platform.IS_WINDOWS:
            return
        if not self._task_exists():
            if not self._run_entry_exists():
                return
            command = self._build_command()
            if self._create_task(command):
                self._remove_legacy_run_entries()
                self.logging.log("info", "Windows autostart migrated from Run entry to scheduled task")
            return
        self._create_task(self._build_command())

    # -- Linux: XDG autostart --------------------------------------------

    def _linux_command(self) -> str:
        if platform.IS_LINUX and is_appimage():
            # An AppImage is a single file: autostart must launch the same
            # image, not a "zapret-zen" command that is not on PATH. APPIMAGE
            # is normally set by the AppImage runtime; ARGV0 is a fallback for
            # launchers that invoke AppRun slightly differently.
            for env_name in ("APPIMAGE", "ARGV0"):
                appimage = os.environ.get(env_name, "").strip()
                if appimage and Path(appimage).is_file():
                    return platform.desktop_exec_quote(appimage)
            self.logging.log(
                "warning",
                "Cannot resolve the AppImage path for autostart",
            )
            return ""
        if self._linux_is_installed():
            # Always go through /usr/bin/zapret-zen: the wrapper exports the
            # install marker that the updater and autostart rely on.
            return "zapret-zen"
        executable = Path(sys.executable)
        if platform.IS_LINUX and not _is_python_executable(executable):
            return platform.desktop_exec_quote(str(executable))
        main_module = Path(__file__).resolve().parents[1] / "main.py"
        python = platform.desktop_exec_quote(str(executable))
        module = platform.desktop_exec_quote(str(main_module))
        return f"{python} {module}"

    def repair_linux_entry(self) -> bool:
        """Rewrite an existing AppImage autostart entry whose target is stale.

        Older entries could point at ``zapret-zen`` (not on PATH for an
        AppImage) or at a previous AppImage path. Preserve the user's enabled
        state by repairing the file in place instead of silently disabling it.
        """
        if not platform.IS_LINUX:
            return False
        target = platform.autostart_desktop_path()
        if not target.is_file():
            return False
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        if "--autostart-launch" not in text:
            return False
        if "X-GNOME-Autostart-enabled=false" in text:
            return False
        if self._linux_entry_is_valid():
            return False
        command = self._linux_command()
        if not command:
            return False
        try:
            target.write_text(self._render_desktop_entry(), encoding="utf-8")
            target.chmod(0o644)
        except OSError:
            return False
        self.logging.log(
            "info",
            "Linux autostart entry repaired",
            path=str(target),
            command=command,
        )
        return True

    @staticmethod
    def _linux_is_installed() -> bool:
        if any(
            os.environ.get(name)
            for name in ("ZAPRET_ZEN_INSTALLED", "ZAPRET_ZEN_PACKAGE_FORMAT", "ZAPRET_ZEN_AUR_INSTALL")
        ):
            return True
        if not getattr(sys, "frozen", False):
            return False
        executable = Path(sys.executable).resolve()
        return any(root in executable.parents for root in (Path("/usr/lib"), Path("/usr/bin"), Path("/opt")))

    def _linux_entry_is_valid(self) -> bool:
        """An existing entry counts only while its command still resolves."""
        target = platform.autostart_desktop_path()
        if not target.is_file():
            return False
        try:
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return True
        for line in lines:
            if not line.startswith("Exec="):
                continue
            try:
                argv = shlex.split(line[len("Exec=") :].strip(), posix=True)
            except ValueError:
                return True
            if not argv:
                return False
            command = argv[0]
            return bool(shutil.which(command) or Path(command).is_file())
        return True

    def _set_enabled_linux(self, enabled: bool) -> bool:
        target = platform.autostart_desktop_path()
        if not enabled:
            try:
                target.unlink(missing_ok=True)
            except OSError as error:
                self.logging.log("warning", "Failed to remove autostart entry", error=str(error))
                return False
            self.logging.log("info", "Linux autostart disabled", path=str(target))
            return True
        command = self._linux_command()
        if not command:
            self.logging.log(
                "warning",
                "Failed to enable autostart: launch command is unavailable",
            )
            return False
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(self._render_desktop_entry(), encoding="utf-8")
            target.chmod(0o644)
        except OSError as error:
            self.logging.log("warning", "Failed to write autostart entry", error=str(error))
            return False
        self.logging.log("info", "Linux autostart enabled", path=str(target))
        return True

    def _render_desktop_entry(self) -> str:
        return (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Zapret-Zen\n"
            "Comment=DPI bypass and network utilities\n"
            f"Exec={self._linux_command()} --autostart-launch\n"
            "Icon=zapret-zen\n"
            "Terminal=false\n"
            "Categories=Network;Utility;\n"
            "X-GNOME-Autostart-enabled=true\n"
            "X-GNOME-Autostart-Delay=5\n"
            "StartupNotify=false\n"
        )

    # -- Windows: планировщик и реестр -----------------------------------

    def _set_enabled_windows(self, enabled: bool) -> bool:
        command = self._build_command()
        self._remove_legacy_run_entries()
        self._delete_task()
        result = False
        if enabled:
            result = self._create_task(command)
            if not result:
                result = self._set_run_entry(command)
        else:
            result = self.is_enabled()
        self.logging.log("info", "Windows autostart changed", enabled=enabled, actual=result, command=command if enabled else "")
        return result

    def _build_command(self) -> str:
        executable = Path(sys.executable)
        if executable.suffix.lower() == ".exe" and executable.name.lower() != "python.exe":
            return f'"{executable}" --autostart-launch'
        main_module = Path(__file__).resolve().parents[1] / "main.py"
        return f'"{executable}" "{main_module}" --autostart-launch'

    def _task_exists(self) -> bool:
        proc = self._run_schtasks(["/Query", "/TN", self.TASK_NAME])
        return proc.returncode == 0

    def _run_entry_exists(self) -> bool:
        if not platform.IS_WINDOWS:
            return False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.RUN_KEY, 0, winreg.KEY_READ) as key:
                for name in (self.APP_NAME, *self.LEGACY_APP_NAMES):
                    try:
                        value, _ = winreg.QueryValueEx(key, name)
                    except FileNotFoundError:
                        continue
                    if str(value or "").strip():
                        return True
        except FileNotFoundError:
            return False
        return False

    def _create_task(self, command: str) -> bool:
        proc = self._run_schtasks(
            [
                "/Create",
                "/F",
                "/SC",
                "ONLOGON",
                "/TN",
                self.TASK_NAME,
                "/TR",
                command,
                "/RL",
                "HIGHEST",
                "/IT",
            ]
        )
        if proc.returncode != 0:
            self.logging.log("warning", "Failed to create autostart task", error=(proc.stderr or proc.stdout or "").strip())
            return False
        return True

    def _delete_task(self) -> None:
        if not platform.IS_WINDOWS:
            return
        proc = self._run_schtasks(["/Delete", "/F", "/TN", self.TASK_NAME])
        if proc.returncode != 0:
            self.logging.log("warning", "Failed to delete autostart task (may require admin)", error=(proc.stderr or proc.stdout or "").strip())

    def _run_schtasks(self, args: list[str]) -> CompletedProcess[str]:
        proc = subprocess.run(
            ["schtasks", *args],
            capture_output=True,
            text=False,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return CompletedProcess(
            proc.args,
            proc.returncode,
            self._decode_process_output(proc.stdout),
            self._decode_process_output(proc.stderr),
        )

    @staticmethod
    def _decode_process_output(output: bytes | None) -> str:
        if not output:
            return ""
        for encoding in ("utf-8-sig", "cp866", "cp1251", "mbcs"):
            try:
                return output.decode(encoding)
            except UnicodeDecodeError:
                continue
            except LookupError:
                continue
        return output.decode("utf-8", errors="replace")

    def _set_run_entry(self, command: str) -> bool:
        if not platform.IS_WINDOWS:
            return False
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self.RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, self.APP_NAME, 0, winreg.REG_SZ, command)
            return self._run_entry_exists()
        except OSError as error:
            self.logging.log("warning", "Failed to create autostart Run entry", error=str(error))
            return False

    def _remove_legacy_run_entries(self) -> None:
        if not platform.IS_WINDOWS:
            return
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                for name in (self.APP_NAME, *self.LEGACY_APP_NAMES):
                    try:
                        winreg.DeleteValue(key, name)
                    except FileNotFoundError:
                        pass
        except FileNotFoundError:
            return
